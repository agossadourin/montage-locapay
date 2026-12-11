"""Serveur de l'éditeur (timeline) : page, projet, médias, export.

Ajouté au même serveur que l'interface principale (127.0.0.1 uniquement).
"""
import glob
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid

import numpy as np
from typing import List

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

import configuration as C
import illustrations as I
import montage_auto as M
import musique as MU
import projet as P
import publication as PUB
import voix as VX

ICI = os.path.dirname(os.path.abspath(__file__))
import chemins

SORTIES = chemins.DOSSIER_APP
ENVOIS = os.path.join(SORTIES, ".envois")
_travaux = {}


def _autorise(chemin, racines):
    vrai = os.path.normcase(os.path.realpath(chemin))             # normcase : C:\ et c:\ sous Windows
    for r in racines:
        r = os.path.normcase(os.path.realpath(r))
        if vrai == r or vrai.startswith(r.rstrip(os.sep) + os.sep):
            return True
    return False


def _projet_path(p, racines):
    if not p or not p.endswith(".projet.json") or not _autorise(p, racines):
        raise HTTPException(403, "Projet non autorisé")
    return p


def lancer_travail(fonction):
    """Exécute fonction(rappel) en tâche de fond ; rappel(fraction, texte) met à jour la progression."""
    job = uuid.uuid4().hex[:8]
    _travaux[job] = {"progression": 0.0, "texte": "", "fini": False, "resultat": None, "erreur": None, "sortie": None}

    def rappel(f, texte=None):
        _travaux[job]["progression"] = round(float(f), 3)
        if texte:
            _travaux[job]["texte"] = texte

    def travail():
        try:
            _travaux[job]["resultat"] = fonction(rappel)
            _travaux[job].update(progression=1.0, fini=True)
        except Exception as e:
            traceback.print_exc()
            _travaux[job].update(fini=True, erreur=str(e))
    threading.Thread(target=travail, daemon=True).start()
    return job


def formes_onde(video, pas=0.05):
    """Amplitudes (0..1) de la voix tous les `pas` secondes, pour dessiner la forme d'onde."""
    cache = os.path.join(SORTIES, ".sources", os.path.basename(video) + f".onde{int(pas * 1000)}.npy")
    if os.path.exists(cache):
        return np.load(cache).tolist()
    sr = 4000
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", video, "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le",
                          "-"], capture_output=True).stdout
    x = np.abs(np.frombuffer(raw, np.int16).astype(np.float32)) / 32768
    n = int(sr * pas)
    pics = x[: len(x) // n * n].reshape(-1, n).max(axis=1) if len(x) >= n else np.zeros(1)
    pics = np.round(np.clip(pics / max(1e-6, np.percentile(pics, 99)), 0, 1), 3)
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    np.save(cache, pics)
    return pics.tolist()


def ajouter_routes(api: FastAPI, racines):
    racines = list(racines) + [SORTIES, ICI]

    @api.get("/editeur", response_class=HTMLResponse)
    def page():
        with open(os.path.join(ICI, "editeur.html"), encoding="utf-8") as f:
            return f.read()

    # ------------------------------------------------------------ visuels (posts et stories)
    import visuels as V
    racines.append(V.DOSSIER)

    @api.get("/visuels", response_class=HTMLResponse)
    def page_visuels():
        with open(os.path.join(ICI, "visuels.html"), encoding="utf-8") as f:
            return f.read()

    @api.get("/visuels/api/etat")
    def visuels_etat():
        cfg = C.charger_config()
        import ia
        return {"charte": V.charger_charte(), "exemples": V.lister_exemples(), "visuels": V.lister_visuels(),
                "identite": cfg["identite"], "formats": V.NOMS_FORMATS, "tailles": V.FORMATS,
                "ia_textes": ia.nom_ia(ia.config_ia(cfg)), "generateur": I.fournisseur_images(cfg)}

    @api.post("/visuels/api/exemples")
    async def visuels_exemples(fichiers: List[UploadFile] = File(...)):
        os.makedirs(V.DOSSIER_EXEMPLES, exist_ok=True)
        gardes = []
        for f in fichiers:
            nom = os.path.basename(f.filename or "exemple.png")
            if not nom.lower().endswith(V.EXT_IMAGES):
                continue
            dest = os.path.join(V.DOSSIER_EXEMPLES, f"{int(time.time() * 1000)}_{nom}")
            with open(dest, "wb") as out:
                shutil.copyfileobj(f.file, out)
            gardes.append(dest)
        return {"ajoutes": len(gardes), "exemples": V.lister_exemples()}

    @api.post("/visuels/api/exemples/retirer")
    async def visuels_retirer(req: Request):
        d = await req.json()
        f = str(d.get("fichier") or "")
        if os.path.dirname(os.path.realpath(f)) != os.path.realpath(V.DOSSIER_EXEMPLES):
            raise HTTPException(403)
        os.makedirs(os.path.join(V.DOSSIER, ".retires"), exist_ok=True)
        shutil.move(f, os.path.join(V.DOSSIER, ".retires", os.path.basename(f)))
        return {"exemples": V.lister_exemples()}

    @api.post("/visuels/api/paquet")
    def visuels_paquet():
        try:
            z = V.preparer_paquet_charte()
        except Exception as e:
            raise HTTPException(400, str(e))
        return {"paquet": z, "nom": os.path.basename(z)}

    @api.post("/visuels/api/charte/importer")
    async def visuels_charte(fichier: UploadFile = File(...)):
        import json
        try:
            charte = V.valider_charte(json.loads((await fichier.read()).decode("utf-8-sig")))
        except Exception as e:
            raise HTTPException(400, f"Charte illisible : {e}")
        return V.sauver_charte(charte)

    @api.put("/visuels/api/charte")
    async def visuels_charte_maj(req: Request):
        return V.sauver_charte(V.valider_charte(await req.json()))

    @api.post("/visuels/api/charte/reinitialiser")
    def visuels_charte_raz():
        if os.path.exists(V.FICHIER_CHARTE):
            os.replace(V.FICHIER_CHARTE, V.FICHIER_CHARTE + ".ancienne")
        return V.charger_charte()

    @api.post("/visuels/api/generer")
    async def visuels_generer(req: Request):
        d = await req.json()
        def travail(rappel):
            vs = V.generer(str(d.get("contexte") or ""), d.get("format") or "carre", n=int(d.get("n") or 6),
                           image_ia=bool(d.get("image_ia")), rappel=rappel)
            return {"visuels": vs}
        return {"job": lancer_travail(travail)}

    @api.post("/visuels/api/detourer")
    async def visuels_detourer(req: Request):
        import asyncio
        d = await req.json()
        f = str(d.get("fichier") or "")
        if not _autorise(f, racines) or not os.path.exists(f):
            raise HTTPException(404, "Image introuvable")
        try:
            return {"fichier": await asyncio.to_thread(V.detourer, f)}
        except Exception as e:
            raise HTTPException(501, str(e))

    @api.put("/visuels/api/visuel")
    async def visuels_sauver(req: Request):
        return V.sauver_visuel(await req.json())

    @api.post("/visuels/api/exporter")
    async def visuels_exporter(req: Request):
        import base64
        d = await req.json()
        png = base64.b64decode(str(d.get("png") or "").split(",")[-1])
        if not png.startswith(b"\x89PNG"):
            raise HTTPException(400, "Image invalide")
        chemin = V.exporter_png(d.get("visuel") or {}, png)
        V.sauver_visuel(d.get("visuel") or {}) if (d.get("visuel") or {}).get("id") else None
        return {"fichier": chemin, "nom": os.path.basename(chemin)}

    @api.get("/editeur/icone.png")
    def icone_app():
        return FileResponse(os.path.join(os.path.dirname(ICI), "macos", "AppIcon.png"), headers={"Cache-Control": "max-age=86400"})

    @api.get("/editeur/polices/{nom:path}")
    def police(nom: str):
        base = os.path.realpath(os.path.join(ICI, "polices"))
        f = os.path.realpath(os.path.join(base, nom))
        if not f.startswith(base + os.sep) or not os.path.exists(f):
            raise HTTPException(404)
        return FileResponse(f, headers={"Cache-Control": "max-age=86400"})

    @api.get("/editeur/api/projets")
    def projets():
        fichiers = sorted(glob.glob(os.path.join(SORTIES, "*.projet.json")), key=os.path.getmtime, reverse=True)
        return [{"chemin": f, "nom": os.path.basename(f)[:-len(".projet.json")],
                 "date": time.strftime("%d/%m/%Y %H:%M", time.localtime(os.path.getmtime(f)))} for f in fichiers[:50]]

    @api.get("/editeur/api/projet")
    def lire(p: str):
        proj = P.charger(_projet_path(p, racines))
        cfg = C.charger_config()
        r = proj.get("reglages", {})
        ident = cfg["identite"]
        return {"projet": proj, "identite": {
            "couleurs": [r.get("couleur_1", ident["couleur_1"]), r.get("couleur_2", ident["couleur_2"])],
            "logo": r.get("fichier_logo") or ident["fichier_logo"],
            "police_serif": r.get("police_serif") or ident["police_serif"],
            "police_grasse": r.get("police_grasse") or ident["police_grasse"]}}

    @api.put("/editeur/api/projet")
    async def ecrire(p: str, req: Request):
        proj = await req.json()
        P.sauver(proj, _projet_path(p, racines))
        return {"ok": True}

    @api.get("/editeur/api/onde")
    def onde(f: str):
        if not _autorise(f, racines):
            raise HTTPException(403)
        return {"pas": 0.05, "pics": formes_onde(f)}

    @api.get("/editeur/media")
    def media(f: str):
        if not _autorise(f, racines) or not os.path.exists(f):
            raise HTTPException(404)
        return FileResponse(f)          # gère les requêtes partielles (Range) nécessaires à la lecture vidéo

    @api.post("/editeur/api/envoyer")
    async def envoyer(fichier: UploadFile = File(...)):
        os.makedirs(ENVOIS, exist_ok=True)
        nom = f"{int(time.time())}_{os.path.basename(fichier.filename or 'fichier')}"
        dest = os.path.join(ENVOIS, nom)
        with open(dest, "wb") as out:
            shutil.copyfileobj(fichier.file, out)
        typ = "video" if dest.lower().endswith(M.EXT_VIDEO) else (
            "audio" if dest.lower().endswith((".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac")) else "image")
        duree = M.duree_video(dest) if typ in ("video", "audio") else None
        return {"chemin": dest, "type": typ, "duree": duree}

    @api.post("/editeur/api/exporter")
    async def exporter(p: str, req: Request):
        chemin = _projet_path(p, racines)
        proj = await req.json()
        P.sauver(proj, chemin)
        base = os.path.basename(chemin)[:-len(".projet.json")]
        sortie = os.path.join(SORTIES, f"{base}_edit_{time.strftime('%Y%m%d-%H%M%S')}.mp4")
        def rendu(rappel):
            P.rendre(proj, sortie, rappel=lambda x: rappel(0.97 * x, "Montage…"))
            credits = [(proj.get("musique") or {}).get("credit")]
            credits += [it.get("credit_licence") for it in proj.get("illustrations", []) if it.get("fichier")]
            credit = "\n".join(dict.fromkeys(c for c in credits if c))       # sans doublons, dans l'ordre
            if credit:        # licences « BY » : crédits à mettre dans la description de la publication
                with open(os.path.splitext(sortie)[0] + "_credits.txt", "w", encoding="utf-8") as f:
                    f.write(credit + "\n")
            rappel(0.98, "Rédaction du post TikTok…")
            post = PUB.post_tiktok(proj)
            PUB.enregistrer(post, sortie)
            return {"credit": credit, "post": post}
        job = lancer_travail(rendu)
        _travaux[job]["sortie"] = sortie
        return {"job": job}

    # ---------- voix ElevenLabs
    @api.get("/editeur/api/voix/etat")
    def voix_etat():
        cle = C.charger_config()["cles"].get("elevenlabs", "")
        try:
            return VX.etat(cle)
        except Exception as e:
            return {"cle": bool(cle), "voix": [], "erreur": str(e)}

    @api.post("/editeur/api/voix/cle")
    async def voix_cle(req: Request):
        cle = str((await req.json()).get("cle") or "").strip()
        cfg = C.charger_config(); cfg["cles"]["elevenlabs"] = cle; C.sauver_config(cfg)
        return voix_etat()

    @api.post("/editeur/api/voix/cloner")
    async def voix_cloner(p: str, req: Request):
        _projet_path(p, racines)
        proj = (await req.json()).get("projet") or {}
        cle = C.charger_config()["cles"].get("elevenlabs", "")
        return {"job": lancer_travail(lambda rappel: (rappel(0.3, "Clonage de votre voix…"), VX.cloner_voix(proj, cle))[1])}

    @api.post("/editeur/api/voix/generer")
    async def voix_generer(p: str, req: Request):
        _projet_path(p, racines)
        d = await req.json()
        proj = d.get("projet") or {}
        if not _autorise(proj.get("video", ""), racines):
            raise HTTPException(403)
        cle = C.charger_config()["cles"].get("elevenlabs", "")
        return {"job": lancer_travail(lambda rappel: VX.refaire_voix(
            proj, d.get("voice_id"), cle, os.path.join(SORTIES, ".voix"), energie=float(d.get("energie", 0.5)),
            nettoyer=bool(d.get("nettoyer", True)), nom_voix=d.get("nom", ""), rappel=rappel))}

    @api.post("/editeur/api/post")
    async def post(p: str, req: Request):
        """Rédige (ou rédige à nouveau) le post TikTok de la vidéo exportée."""
        _projet_path(p, racines)
        d = await req.json()
        proj, sortie = d.get("projet") or {}, d.get("sortie") or ""
        def rediger(rappel):
            rappel(0.2, "Rédaction du post TikTok…")
            pst = PUB.post_tiktok(proj)
            if sortie and _autorise(sortie, racines):
                PUB.enregistrer(pst, sortie)
            return pst
        return {"job": lancer_travail(rediger)}

    @api.get("/editeur/api/etat")
    def etat(job: str):
        if job not in _travaux:
            raise HTTPException(404)
        return _travaux[job]

    @api.post("/editeur/api/nouveau")
    async def nouveau(fichiers: List[UploadFile] = File(...)):
        os.makedirs(ENVOIS, exist_ok=True)
        chemins = []
        for f in fichiers:
            dest = os.path.join(ENVOIS, f"{int(time.time() * 1000)}_{os.path.basename(f.filename or 'video.mp4')}")
            with open(dest, "wb") as out:
                shutil.copyfileobj(f.file, out)
            chemins.append(dest)
        nom = os.path.splitext(os.path.basename(fichiers[0].filename or "projet"))[0][:40]
        return {"job": lancer_travail(lambda rappel: P.nouveau(
            chemins, nom=nom, rappel=lambda x: rappel(0.05 + 0.9 * x, "Préparation des vidéos…")))}

    @api.post("/editeur/api/auto")
    async def auto(p: str, req: Request):
        chemin = _projet_path(p, racines)
        proj = await req.json()
        P.sauver(proj, chemin)

        def travail(rappel):
            nouveau_proj = P.auto(proj, rappel=rappel)
            P.sauver(nouveau_proj, chemin)
            return {"ok": True}
        return {"job": lancer_travail(travail)}

    @api.get("/editeur/api/config")
    def config():
        cfg = C.charger_config()
        return {"style": cfg["style_actif"], "images": bool(cfg["cles"].get("pexels") or cfg["cles"].get("pixabay")),
                "claude": bool(cfg["cles"].get("anthropic")), "gemini": bool(cfg["cles"].get("gemini")),
                "generateur": I.fournisseur_images(cfg)}

    @api.post("/editeur/api/chercher")
    async def chercher(req: Request):
        d = await req.json()
        cles = C.charger_config()["cles"]
        return I.rechercher(str(d.get("requete", "")).strip(), cles)

    @api.post("/editeur/api/generer")
    async def generer(req: Request):
        d = await req.json()
        cfg = C.charger_config()
        if d.get("type") == "video":
            return generer_video(d, cfg)
        fourn = I.fournisseur_images(cfg)
        if not fourn:
            raise HTTPException(400, "Ajoutez Cloudflare (gratuit) ou une clé Gemini dans ⚙️ Paramètres › Clés API.")
        consigne = str(d.get("prompt") or "").strip() or I.prompt_illustration(
            d, (cfg.get("illustrations") or {}).get("contexte", ""), fourn)
        try:
            import asyncio
            fichier = await asyncio.to_thread(I.generer, consigne, cfg, fourn)
        except Exception as e:
            raise HTTPException(502, str(e))
        return {"fichier": fichier, "type": "image", "prompt": consigne}

    def generer_video(d, cfg):
        """Plan vidéo Gemini Omni Flash (1 à 3 min) : tâche de fond, avec progression estimée."""
        cle = (cfg.get("cles") or {}).get("gemini", "")
        if not cle:
            raise HTTPException(400, "Les vidéos IA demandent une clé Gemini : ajoutez-la dans ⚙️ Paramètres › Clés API.")
        image = str(d.get("image") or "")
        if image and (not _autorise(image, racines) or not os.path.exists(image)):
            raise HTTPException(404, "Image de départ introuvable")
        contexte = (cfg.get("illustrations") or {}).get("contexte", "")
        consigne = (I.consigne_video(d.get("prompt"), animer=bool(image)) if str(d.get("prompt") or "").strip() or image
                    else I.prompt_video(d, contexte))

        def travail(rappel):
            import concurrent.futures as cf
            rappel(0.02, "Gemini crée la vidéo (1 à 3 min)…")
            with cf.ThreadPoolExecutor(1) as ex:
                f = ex.submit(I.generer_video, consigne, cle, image or None)
                debut = time.time()
                while not f.done():
                    ecoule = time.time() - debut
                    rappel(min(0.95, 0.02 + ecoule / 150), f"Gemini crée la vidéo… {int(ecoule)} s")
                    time.sleep(1)
                return {"fichier": f.result(), "type": "video", "prompt": consigne}
        return {"job": lancer_travail(travail), "prompt": consigne}

    @api.post("/editeur/api/style/analyser")
    async def analyser_style(fichier: UploadFile = File(...)):
        """Analyse d'une vidéo modèle (en tâche de fond) → style + couleurs."""
        os.makedirs(ENVOIS, exist_ok=True)
        dest = os.path.join(ENVOIS, f"{int(time.time())}_modele_{os.path.basename(fichier.filename or 'video.mp4')}")
        with open(dest, "wb") as out:
            shutil.copyfileobj(fichier.file, out)
        nom = os.path.splitext(os.path.basename(fichier.filename or "Modèle"))[0][:30]

        def travail(rappel):
            import analyse_style as A
            import ia
            from dataclasses import asdict
            details = {}
            p, rapport = A.analyser(dest, cle_api=ia.config_ia(C.charger_config()), details=details,
                                    rappel=lambda f, t: rappel(0.05 + 0.9 * f, t))
            return {"profil": asdict(p), "rapport": rapport, "couleurs": details.get("couleurs", []),
                    "nom": f"Style {nom}", "ia": ia.nom_ia(ia.config_ia(C.charger_config()))}
        return {"job": lancer_travail(travail)}

    @api.post("/editeur/api/style/paquet")
    async def paquet_style(fichier: UploadFile = File(...)):
        """Prépare le paquet à déposer dans une conversation avec Claude (analyse fine sans clé API)."""
        os.makedirs(ENVOIS, exist_ok=True)
        dest = os.path.join(ENVOIS, f"{int(time.time())}_modele_{os.path.basename(fichier.filename or 'video.mp4')}")
        with open(dest, "wb") as out:
            shutil.copyfileobj(fichier.file, out)
        nom = os.path.splitext(os.path.basename(fichier.filename or "modele"))[0][:30]

        def travail(rappel):
            import analyse_style as A
            z = A.preparer_pour_claude(dest, os.path.join(SORTIES, "Pour Claude"), nom=nom,
                                       rappel=lambda f, t: rappel(0.05 + 0.9 * f, t))
            return {"paquet": z, "nom": os.path.basename(z)}
        return {"job": lancer_travail(travail)}

    @api.post("/editeur/api/style/importer")
    async def importer_style(fichier: UploadFile = File(...)):
        """Fichier .raccord-style.json rendu par Claude → style prêt à appliquer."""
        import json
        import analyse_style as A
        try:
            return A.lire_style_claude(json.loads((await fichier.read()).decode("utf-8-sig")))
        except Exception as e:
            raise HTTPException(400, f"Fichier de style illisible : {e}")

    @api.post("/editeur/api/style/appliquer")
    async def appliquer_style(p: str, req: Request):
        chemin = _projet_path(p, racines)
        d = await req.json()
        proj = P.appliquer_style(d["projet"], d["profil"], d.get("couleurs"))
        if d.get("enregistrer"):
            nom = (str(d.get("nom") or "").strip() or "Style copié")[:40]
            C.sauver_style(nom, C.ProfilStyle.depuis(d["profil"]))
        P.sauver(proj, chemin)
        return {"projet": proj}

    @api.post("/editeur/api/rythme")
    async def rythme(req: Request):
        """Cale le projet (envoyé) sur les temps forts de sa musique et le renvoie modifié."""
        import asyncio
        import rythme as RY
        proj = await req.json()
        if not ((proj.get("musique") or {}).get("fichier") and _autorise(proj["musique"]["fichier"], racines)):
            raise HTTPException(400, "Ajoutez d'abord une musique.")
        try:
            n = await asyncio.to_thread(RY.caler, proj)
        except Exception as e:
            raise HTTPException(502, f"Analyse du rythme impossible : {e}")
        return {"projet": proj, "deplaces": n, "tempo": (proj.get("musique") or {}).get("tempo")}

    @api.post("/editeur/api/consigne")
    async def consigne(req: Request):
        d = await req.json()
        cfg = C.charger_config()
        contexte = (cfg.get("illustrations") or {}).get("contexte", "")
        if d.get("type") == "video":
            return {"prompt": I.prompt_video(d, contexte)}
        return {"prompt": I.prompt_illustration(d, contexte, I.fournisseur_images(cfg))}

    @api.post("/editeur/api/prendre")
    async def prendre(req: Request):
        r = await req.json()
        return {"fichier": I.telecharger(r), "type": r.get("type", "image")}

    @api.get("/editeur/api/ambiances")
    def ambiances():
        return MU.AMBIANCES

    @api.get("/editeur/api/musiques")
    def musiques(q: str):
        try:
            return MU.rechercher(q)
        except Exception as e:
            raise HTTPException(502, f"Recherche de musique impossible : {e}")

    @api.post("/editeur/api/musique/prendre")
    async def prendre_musique(req: Request):
        r = await req.json()
        try:
            return {"fichier": MU.telecharger(r), "credit": r.get("credit", ""), "titre": r.get("titre", "")}
        except Exception as e:
            raise HTTPException(502, f"Téléchargement impossible : {e}")

    @api.post("/editeur/api/ouvrir")
    def ouvrir(f: str, mode: str = "lire"):
        if not _autorise(f, racines) or not os.path.exists(f):
            raise HTTPException(404)
        import systeme as S
        (S.ouvrir_fichier if mode == "lire" else S.montrer)(f)
        return {"ok": True}

    return api
