"""Refaire la voix avec ElevenLabs (Voice Changer) : même texte, même rythme, voix plus propre ou plus dynamique.

Seuls les passages gardés au montage sont envoyés (économie de crédits : 1 000 crédits par minute traitée).
La voix transformée est recalée sur la source (corrélation de l'enveloppe) et posée aux mêmes instants dans un
fichier WAV de la durée de la source : les lèvres restent synchronisées, et l'export l'utilise à la place du son
d'origine. Morceaux de 4 min 30 au plus (la limite d'ElevenLabs est de 5 min).
"""
import io
import json
import os
import subprocess
import time
import wave

import numpy as np

URL = "https://api.elevenlabs.io/v1"
MODELE_STS = "eleven_multilingual_sts_v2"
SR = 44100
MORCEAU_MAX = 270.0                 # secondes envoyées par requête
MARGE = 0.15                        # secondes ajoutées autour de chaque passage gardé
CREDITS_PAR_MINUTE = 1000


class ErreurVoix(Exception):
    pass


def _client(client=None, timeout=300):
    import httpx
    return client or httpx.Client(timeout=timeout)


def _erreur(r, action):
    try:
        d = r.json().get("detail")
        detail = d.get("message") if isinstance(d, dict) else str(d or "")
        statut = d.get("status") if isinstance(d, dict) else ""
    except Exception:
        detail, statut = r.text[:200], ""
    if r.status_code == 401:
        return ErreurVoix("Clé ElevenLabs refusée : vérifiez-la (elevenlabs.io › Profil › Clés API).")
    if statut == "quota_exceeded" or "quota" in detail.lower() or "credits" in detail.lower():
        return ErreurVoix("Crédits ElevenLabs épuisés pour ce mois : rechargez ou changez de formule.")
    if "voice_cloning" in statut or "clone" in detail.lower() and r.status_code in (400, 403):
        return ErreurVoix("Le clonage de voix demande la formule Starter d'ElevenLabs (ou plus).")
    return ErreurVoix(f"ElevenLabs n'a pas pu {action} ({r.status_code}) : {detail}")


# ---------------------------------------------------------------- compte et voix
def etat(cle, client=None):
    """Formule, crédits et voix disponibles (les voix clonées d'abord)."""
    if not cle:
        return {"cle": False, "voix": []}
    c = _client(client, 30)
    h = {"xi-api-key": cle}
    r = c.get(URL + "/user/subscription", headers=h)
    if r.status_code != 200:
        raise _erreur(r, "lire votre compte")
    s = r.json()
    r = c.get(URL + "/voices", headers=h)
    if r.status_code != 200:
        raise _erreur(r, "lister les voix")
    voix = [{"id": v["voice_id"], "nom": v.get("name", ""), "categorie": v.get("category", "")}
            for v in r.json().get("voices", [])]
    voix.sort(key=lambda v: (v["categorie"] not in ("cloned", "professional", "generated"), v["nom"].lower()))
    utilises, limite = int(s.get("character_count") or 0), int(s.get("character_limit") or 0)
    return {"cle": True, "formule": s.get("tier", ""), "credits_restants": max(0, limite - utilises),
            "credits_limite": limite, "clonage": bool(s.get("can_use_instant_voice_cloning", True)), "voix": voix}


# ---------------------------------------------------------------- audio
def lire_audio(fichier, debut=0.0, duree=None, sr=SR):
    cmd = ["ffmpeg", "-loglevel", "error", "-ss", f"{debut:.3f}", "-i", fichier]
    if duree:
        cmd += ["-t", f"{duree:.3f}"]
    brut = subprocess.run(cmd + ["-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"], capture_output=True).stdout
    return np.frombuffer(brut, np.float32).copy()


def en_wav(signal, sr=SR):
    tampon = io.BytesIO()
    with wave.open(tampon, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((np.clip(signal, -1, 1) * 32767).astype("<i2").tobytes())
    return tampon.getvalue()


def depuis_audio(octets, sr=SR):
    """Décode la réponse (MP3) d'ElevenLabs en mono float32."""
    p = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "-", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
                       input=octets, capture_output=True)
    if p.returncode != 0 or not p.stdout:
        raise ErreurVoix("Réponse audio d'ElevenLabs illisible.")
    return np.frombuffer(p.stdout, np.float32).copy()


def plages(proj, duree_source=None):
    """Passages de la source gardés au montage, fusionnés, avec une petite marge."""
    fin = float(duree_source or proj.get("duree_source") or 1e9)
    zs = sorted((max(0.0, float(c["a"]) - MARGE), min(fin, float(c["b"]) + MARGE)) for c in proj.get("clips") or [])
    out = []
    for a, b in zs:
        if out and a <= out[-1][1] + 0.3:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [[round(a, 3), round(b, 3)] for a, b in out if b - a > 0.05]


def morceaux(pls, maxi=MORCEAU_MAX):
    """Regroupe les passages en envois de `maxi` secondes au plus (un passage trop long est découpé)."""
    envois, cur, tot = [], [], 0.0
    for a, b in pls:
        while b - a > maxi:                                   # passage plus long qu'un envoi
            if cur:
                envois.append(cur); cur, tot = [], 0.0
            envois.append([[a, a + maxi]]); a += maxi
        if tot + (b - a) > maxi and cur:
            envois.append(cur); cur, tot = [], 0.0
        cur.append([a, b]); tot += b - a
    if cur:
        envois.append(cur)
    return envois


def _enveloppe(x, sr=SR, pas=0.01):
    n = int(sr * pas)
    k = len(x) // n
    return np.abs(x[:k * n]).reshape(k, n).mean(axis=1) if k else np.zeros(1)


def recaler(entree, sortie, sr=SR, max_decalage=0.4):
    """Décale la sortie pour qu'elle colle à l'entrée (retard d'encodage, légers écarts) ; même longueur.
    Renvoie (sortie recalée, décalage en secondes : > 0 = la sortie était en retard)."""
    ea, eb = _enveloppe(entree, sr), _enveloppe(sortie, sr)
    m, n, d = int(max_decalage / 0.01), min(len(ea), len(eb)), 0
    if n > 2 * m + 10:
        a, b = ea[:n] - ea[:n].mean(), eb[:n] - eb[:n].mean()
        meilleur = -np.inf
        for k in range(-m, m + 1):
            sc = float(np.dot(a[:n - k], b[k:n])) if k >= 0 else float(np.dot(a[-k:n], b[:n + k]))
            if sc > meilleur:
                meilleur, d = sc, k
    k = int(d * 0.01 * sr)
    sortie = sortie[k:] if k >= 0 else np.concatenate([np.zeros(-k, np.float32), sortie])
    if len(sortie) < len(entree):
        sortie = np.concatenate([sortie, np.zeros(len(entree) - len(sortie), np.float32)])
    return sortie[:len(entree)], d * 0.01


def reglages_energie(energie):
    """0 = naturelle (proche de l'original), 1 = très dynamique (plus expressive)."""
    e = min(1.0, max(0.0, float(energie)))
    return {"stability": round(0.55 - 0.3 * e, 2), "similarity_boost": 0.85, "style": round(0.4 * e, 2),
            "use_speaker_boost": True}


def convertir(signal, voice_id, cle, energie=0.5, nettoyer=True, client=None, modele=MODELE_STS):
    c = _client(client)
    r = c.post(f"{URL}/speech-to-speech/{voice_id}", params={"output_format": "mp3_44100_128"},
               headers={"xi-api-key": cle},
               data={"model_id": modele, "voice_settings": json.dumps(reglages_energie(energie)),
                     "remove_background_noise": "true" if nettoyer else "false"},
               files={"audio": ("voix.wav", en_wav(signal), "audio/wav")})
    if r.status_code != 200:
        raise _erreur(r, "transformer la voix")
    return depuis_audio(r.content)


def refaire_voix(proj, voice_id, cle, dossier, energie=0.5, nettoyer=True, nom_voix="", rappel=None, client=None):
    """Transforme la voix des passages gardés ; renvoie la description à ranger dans proj["voix"]."""
    if not cle:
        raise ErreurVoix("Ajoutez d'abord votre clé ElevenLabs.")
    source = proj["video"]
    duree = float(proj.get("duree_source") or 0) or None
    pls = plages(proj, duree)
    if not pls:
        raise ErreurVoix("Aucun passage gardé à traiter.")
    complet = lire_audio(source)
    total = np.zeros(len(complet), np.float32)
    envois = morceaux(pls)
    fondu = int(0.012 * SR)
    for i, envoi in enumerate(envois):
        if rappel:
            rappel(0.05 + 0.9 * i / len(envois), f"ElevenLabs : morceau {i + 1} sur {len(envois)}…")
        segs = [complet[int(a * SR):int(b * SR)] for a, b in envoi]
        entree = np.concatenate(segs)
        sortie, _ = recaler(entree, convertir(entree, voice_id, cle, energie, nettoyer, client=client))
        o = 0
        for (a, b), sg in zip(envoi, segs):
            morceau = sortie[o:o + len(sg)].copy(); o += len(sg)
            if len(morceau) > 2 * fondu:                       # micro-fondus : pas de clic aux raccords
                morceau[:fondu] *= np.linspace(0, 1, fondu); morceau[-fondu:] *= np.linspace(1, 0, fondu)
            i0 = int(a * SR)
            total[i0:i0 + len(morceau)] = morceau[:max(0, len(total) - i0)]
    os.makedirs(dossier, exist_ok=True)
    base = os.path.splitext(os.path.basename(source))[0][:40]
    fichier = os.path.join(dossier, f"{base}_voix_{time.strftime('%Y%m%d-%H%M%S')}.wav")
    with open(fichier, "wb") as f:
        f.write(en_wav(total))
    minutes = sum(b - a for a, b in pls) / 60
    if rappel:
        rappel(1.0, "Voix prête")
    return {"fichier": fichier, "voice_id": voice_id, "nom": nom_voix, "energie": float(energie),
            "nettoyer": bool(nettoyer), "plages": pls, "minutes": round(minutes, 2), "actif": True}


def cloner_voix(proj, cle, nom="Ma voix (Raccord)", secondes=90, client=None):
    """Clone instantané de la voix à partir des passages gardés (≈ 1 min 30 de parole)."""
    if not cle:
        raise ErreurVoix("Ajoutez d'abord votre clé ElevenLabs.")
    pls, segs, tot = plages(proj), [], 0.0
    for a, b in pls:
        if tot >= secondes:
            break
        d = min(b - a, secondes - tot)
        segs.append(lire_audio(proj["video"], a, d)); tot += d
    if tot < 20:
        raise ErreurVoix("Il faut au moins 20 secondes de parole dans le montage pour cloner la voix.")
    r = _client(client, 120).post(URL + "/voices/add", headers={"xi-api-key": cle},
                                  data={"name": nom, "remove_background_noise": "true",
                                        "description": "Voix clonée depuis Raccord"},
                                  files=[("files", ("echantillon.wav", en_wav(np.concatenate(segs)), "audio/wav"))])
    if r.status_code != 200:
        raise _erreur(r, "cloner la voix")
    return {"id": r.json()["voice_id"], "nom": nom}
