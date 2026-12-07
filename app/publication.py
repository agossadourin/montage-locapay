"""Post TikTok prêt à copier-coller, rédigé à partir de ce qui est dit dans la vidéo montée.

`post_tiktok(proj)` renvoie {"texte", "accroche", "description", "appel", "hashtags", "par"} :
- avec l'IA configurée (Ollama en local, ou Claude par l'API) : accroche, description, appel et hashtags rédigés ;
- sinon : des règles simples (première phrase en accroche, mots les plus parlants en hashtags).
Les crédits des musiques et illustrations sous licence « BY » sont ajoutés à la fin (ils doivent figurer dans
la description de la publication). Ne lève jamais d'exception.
"""
import re
import unicodedata
from collections import Counter

import configuration as C
import montage_auto as M

LIMITE_TIKTOK = 4000            # caractères d'une description TikTok

CONSIGNE = """Tu es community manager TikTok. Rédige la description (légende) d'une vidéo TikTok de {marque}, en français.
Contexte de la marque : {contexte}
Mots importants pour la marque : {vocabulaire}

Voici ce qui est dit dans la vidéo :
« {transcription} »

Règles :
- "accroche" : première ligne qui donne envie de regarder jusqu'au bout (question ou promesse), 4 à 12 mots, 1 émoji au plus.
- "description" : 1 à 3 phrases courtes, naturelles, qui résument l'intérêt de la vidéo, sans répéter l'accroche.
- "appel" : appel à l'action court (commenter, s'abonner, enregistrer la vidéo, télécharger l'app…), avec 1 émoji au plus.
- "hashtags" : 4 à 6 hashtags pertinents et réellement utilisés sur TikTok : 1 de la marque, 2 à 3 sur le sujet,
  1 de lieu si la vidéo parle d'un pays ou d'une ville, et 1 large (ex. pourtoi). Sans espaces.
- Tutoiement si la vidéo tutoie, vouvoiement sinon. Pas de guillemets autour des textes.
Réponds UNIQUEMENT avec un objet JSON :
{{"accroche": "...", "description": "...", "appel": "...", "hashtags": ["...", "..."]}}"""

APPELS = ["Dis-moi en commentaire ce que tu en penses 👇", "Abonne-toi pour ne pas rater la suite 🔔",
          "Enregistre la vidéo pour la retrouver plus tard 📌"]


def texte_video(proj):
    """Ce qui est dit dans la vidéo montée : les mots des sous-titres gardés, dans l'ordre des plans."""
    mots = [(float(m["t"]), m["w"]) for st in proj.get("sous_titres") or [] for m in st.get("mots") or []
            if m.get("w")]
    sortie = []
    for c in proj.get("clips") or []:
        sortie += [w for t, w in sorted(mots) if float(c["a"]) <= t < float(c["b"])]
    if not proj.get("clips"):
        sortie = [w for _, w in sorted(mots)]
    texte = " ".join(sortie)
    texte = re.sub(r"\s+([,.…])", r"\1", texte)                    # (typographie française : « vous ? » garde l'espace)
    texte = re.sub(r"(\w)\s+(['’])\s*", r"\1'", texte)              # « c 'est » → « c'est »
    texte = re.sub(r"(\w)\s+-(vous|nous|tu|il|elle|ils|elles|on|je|moi|toi|le|la|les|y|en)\b", r"\1-\2", texte)
    texte = re.sub(r"([.!?])(?=[A-ZÀ-Ý])", r"\1 ", texte)
    return re.sub(r"\s+", " ", texte).strip()


def _phrases(texte):
    return [p.strip() for p in re.split(r"(?<=[.!?…])\s+(?=[A-ZÀ-Ý«\"0-9])", texte) if len(p.split()) >= 3]


def _couper(phrase, n_mots):
    mots = phrase.split()
    if len(mots) <= n_mots:
        return phrase.strip()
    return " ".join(mots[:n_mots]).rstrip(",;:") + "…"


def hashtag(mot):
    """« Bénin » → « #Benin », « location meublée » → « #LocationMeublee » (lettres et chiffres seulement)."""
    s = unicodedata.normalize("NFKD", str(mot).lstrip("#")).encode("ascii", "ignore").decode()
    parties = re.findall(r"[A-Za-z0-9]+", s)
    if not parties:
        return ""
    if len(parties) == 1:
        p = parties[0]
        return "#" + (p if any(ch.isupper() for ch in p[1:]) else p[:1].upper() + p[1:])
    return "#" + "".join(p[:1].upper() + p[1:] for p in parties)


SALUTATION = re.compile(r"^(salut|bonjour|bonsoir|hello|coucou|hey|yo)\b", re.I)


def _mots_parlants(texte, n=3, exclure=()):
    vides = M.STOP | M.FAIBLES | M.HESITATIONS | {"aussi", "faut", "veux", "peut", "peux", "être", "avoir", "quelque",
                                                  "chose", "choses", "parce", "beaucoup", "toujours", "jamais", "rien",
                                                  "besoin", "temps", "fois", "années", "journées", "gens", "monde",
                                                  "malheureusement", "félicitations", "bientôt", "sortie"}
    compte = Counter()
    for m in re.findall(r"[\wÀ-ÿ'-]+", texte.lower()):
        m = m.split("'")[-1]
        verbe_ou_adverbe = re.search(r"(er|ir|re|ez|ons|ent|ait|ais|ant|ment|é|ée|és|ées)$", m)
        if len(m) >= 5 and m not in vides and not m.isdigit() and m not in exclure and not verbe_ou_adverbe:
            compte[m] += 1
    return [m for m, k in compte.most_common(n * 3) if k >= 1][:n]


def _lieux(*textes):
    tout = " ".join(t or "" for t in textes)
    lieux = []
    for nom in ("Bénin", "Cotonou", "Porto-Novo", "Abomey-Calavi", "Parakou", "Togo", "Lomé", "Côte d'Ivoire",
                "Abidjan", "Sénégal", "Dakar", "Cameroun", "France", "Paris", "Afrique"):
        if re.search(r"\b" + re.escape(nom) + r"\b", tout, re.I):
            lieux.append(nom)
    return lieux


def _credits(proj):
    credits = [(proj.get("musique") or {}).get("credit")]
    credits += [it.get("credit_licence") for it in proj.get("illustrations", []) if it.get("fichier")]
    return list(dict.fromkeys(c for c in credits if c))


def assembler(accroche, description, appel, hashtags, credits=()):
    blocs = [accroche.strip(), description.strip(), appel.strip(), " ".join(hashtags)]
    if credits:
        blocs.append("Crédits : " + " · ".join(credits))
    return "\n\n".join(b for b in blocs if b)[:LIMITE_TIKTOK]


def _nettoyer_hashtags(liste, marque):
    vus, sortie = set(), []
    for h in [marque, *liste]:
        t = hashtag(h) if h else ""
        if t.lower() in ("#pourtoi", "#fyp", "#foryou", "#foryoupage"):
            t = t.lower()
        if t and len(t) > 2 and t.lower() not in vus:
            vus.add(t.lower()); sortie.append(t)
    return sortie[:6]


def post_regles(proj, cfg):
    texte = texte_video(proj)
    marque = (cfg.get("identite") or {}).get("nom") or ""
    marque = "" if marque == "Ma marque" else marque
    ph = _phrases(texte) or ([texte] if texte else [])
    # accroche : la première vraie phrase (on saute « Salut les… », « Bonjour à tous »), raccourcie
    utiles = [p for p in ph if not SALUTATION.match(p)] or ph
    accroche = _couper(utiles[0], 14) if utiles else "Regarde jusqu'au bout 👀"
    description = " ".join(_couper(p, 24) for p in utiles[1:3])
    vocab = [v.strip() for v in (cfg.get("vocabulaire") or "").split(",") if v.strip()]
    sujets = [v for v in vocab if v.lower() != marque.lower() and re.search(r"\b" + re.escape(v) + r"\b", texte, re.I)]
    sujets += _mots_parlants(texte, 3, exclure={marque.lower()} | {s.lower() for s in sujets})
    contexte = (cfg.get("illustrations") or {}).get("contexte", "")
    lieux = _lieux(texte, contexte)[:1]
    tags = _nettoyer_hashtags([*sujets[:3], *lieux], marque) + ["#pourtoi"]
    appel = APPELS[len(texte) % len(APPELS)]
    return {"accroche": accroche, "description": description, "appel": appel, "hashtags": tags, "par": "règles"}


def post_tiktok(proj, cfg=None, demander=None):
    """Post TikTok complet (texte prêt à coller + morceaux). IA si configurée, sinon règles. Ne lève jamais."""
    cfg = cfg or C.charger_config()
    regles = post_regles(proj, cfg)
    import ia
    conf = ia.config_ia(cfg)
    out = regles
    transcription = texte_video(proj)
    if (conf or demander) and transcription:
        try:
            marque = (cfg.get("identite") or {}).get("nom") or "la marque"
            d = (demander or ia.demander_json)(conf, CONSIGNE.format(
                marque=marque, contexte=(cfg.get("illustrations") or {}).get("contexte") or "—",
                vocabulaire=cfg.get("vocabulaire") or "—", transcription=transcription[:3500]))
            tags = _nettoyer_hashtags([h for h in (d.get("hashtags") or []) if isinstance(h, str)],
                                      "" if marque in ("la marque", "Ma marque") else marque)
            out = {"accroche": str(d.get("accroche") or regles["accroche"]).strip().strip('"«» ')[:150],
                   "description": str(d.get("description") or regles["description"]).strip().strip('"«» ')[:600],
                   "appel": str(d.get("appel") or regles["appel"]).strip().strip('"«» ')[:150],
                   "hashtags": tags if len(tags) >= 3 else regles["hashtags"],
                   "par": ia.nom_ia(conf) if conf else "IA"}
        except Exception as e:                       # IA absente, lente ou réponse illisible : les règles suffisent
            print("Post TikTok par IA impossible :", e)
    out["credits"] = _credits(proj)
    out["texte"] = assembler(out["accroche"], out["description"], out["appel"], out["hashtags"], out["credits"])
    return out


def enregistrer(post, sortie_video):
    """Écrit le post à côté de la vidéo : « ma_video_tiktok.txt »."""
    import os
    chemin = os.path.splitext(sortie_video)[0] + "_tiktok.txt"
    with open(chemin, "w", encoding="utf-8") as f:
        f.write(post["texte"] + "\n")
    return chemin
