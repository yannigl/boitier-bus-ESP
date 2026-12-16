# app.py - afficheur de prochains passages de bus (ESP32 + ST7796 480x320)
#
# Lance par main.py (l'amorceur) apres la mise a jour depuis GitHub.
# Le relais (relais/relais_bus.py) doit tourner sur le PC ou le NAS.
#
# Test depuis Thonny : creer un fichier vide "noupdate" sur la carte (sinon le
# demarrage ecrase tes modifications), puis ouvrir ce fichier et F5.

import gc
import sys
import time

from machine import Pin

import lcd
import wifi

try:
    import touch                           # ecran tactile (optionnel)
except Exception as _e:
    touch = None
    print("touch:", _e)

try:
    import ntptime
except ImportError:
    ntptime = None

try:
    import urequests as rq
except ImportError:
    import requests as rq

# ---- a regler ---------------------------------------------------------
RELAIS = "http://192.168.1.160:8080/bus"   # IP de la machine qui fait tourner le relais
TITRE = "Hoche - Ternes - Etoile"          # 26 caracteres max, sans accents
PERIODE = 15                               # secondes entre deux lectures du relais

# Plages d'allumage (heure de Paris) : jour (0 = lundi ... 6 = dimanche) -> [(debut, fin)]
# Hors de ces plages l'ecran est eteint et la carte ne contacte plus le relais.
FENETRES = {j: [((7, 30), (8, 15))] for j in range(5)}   # lundi a vendredi
FENETRES[5] = [((9, 0), (11, 0))]                          # samedi
FENETRES[6] = [((9, 0), (11, 0))]                          # dimanche
# Ping healthchecks.io a chaque demarrage de la carte ("" pour desactiver)
PERIODE_PING = 3600          # secondes entre deux pings healthchecks (le check attend au moins 1 par jour)
HC_DEMARRAGE = "https://hc-ping.com/3594795f-86a5-4a04-be77-ba25f734c535"
PIN_BOUTON = 0                             # bouton BOOT de la carte (appui = niveau bas)
DUREE_DEMARRAGE = 2 * 60                   # secondes d'allumage a chaque demarrage (0 = aucun)
DUREE_BOUTON = 10 * 60                     # secondes d'allumage apres un appui

# Fond blanc, texte noir (mettre False pour un fond noir)
THEME_CLAIR = True
FOND, TEXTE = (lcd.WHITE, lcd.BLACK) if THEME_CLAIR else (lcd.BLACK, lcd.WHITE)


def rgb(r, g, b):
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


# Couleurs des lignes (palette Ile-de-France Mobilites)
ROUGE = rgb(227, 5, 28)
VERT_M6 = rgb(110, 202, 151)
BLEU = rgb(0, 100, 176)
JAUNE = rgb(255, 206, 0)
BLANC, NOIR = lcd.WHITE, lcd.BLACK
JAUNE_MIN = rgb(255, 206, 0)               # minutes en temps reel
JAUNE_THEO = rgb(150, 120, 0)              # minutes theoriques (pas de temps reel)
GRIS_FIN = rgb(200, 200, 200)
STATUT_COULEUR = (rgb(0, 160, 60), rgb(255, 140, 0), rgb(230, 30, 30))   # normal, perturbe, interrompu
STATUT_TEXTE = ("Normal", "Perturbe", "Interrompu")
STATUT_INCONNU = rgb(190, 190, 190)
GRIS_TXT = rgb(110, 110, 110)

# Lignes affichees, de haut en bas :
#   (identifiant du relais, pictogramme, texte du pictogramme, couleur, couleur du texte,
#    libelle ou None, horaires ?)
LIGNES = (
    ("43o", "bus", "43", ROUGE, BLANC, "Bagatelle", True),
    ("m2", "metro", "2", BLEU, BLANC, "Nation", True),
    ("m1", "metro", "1", JAUNE, NOIR, None, True),
    ("m6", "metro", "6", VERT_M6, NOIR, "Nation", True),
    ("a", "rer", "A", ROUGE, BLANC, None, True),
)
# -----------------------------------------------------------------------

NB_LIGNES = len(LIGNES)
LARGEUR = 480
DX = 30                  # decalage a droite des logos/textes : place pour la pastille de statut
H_ENTETE = 32
H_LIGNE = 51                               # 32 (entete) + 5 x 51 + 33 (pied) = 320 pixels
Y_HORLOGE = 300                            # pied de page : de 287 a 320
X_HORLOGE = 296                            # "15/11 16:27" : 11 car. x 16 px = 176 px
X_VOYANT = 462

_msg = None                                # message plein ecran actuellement affiche
_cache = [None] * NB_LIGNES                # dernier contenu dessine de chaque ligne
_statique = False                          # pictogrammes et libelles dessines ?

_heure_ok = False                          # l'horloge a-t-elle ete reglee par NTP ?
_synchro_ms = None
_horloge_txt = ""
_temp_txt = None                           # derniere temperature affichee
_valide = False                            # la mise a jour a-t-elle ete validee ?
_allume = False                            # l'ecran est-il allume ?
_force = None                              # ticks_ms de fin d'allumage force par le bouton
_dernier_ok = None                         # ticks_ms de la derniere lecture reussie
_age_relais = 0
_page = None                               # indice de la ligne dont la page detail est ouverte
_page_fin = None                           # ticks_ms du retour automatique a la liste
_detail = None                             # module detail (charge a la demande)


# ---------------------------------------------------------------- heure

def _dernier_dimanche(an, mois):
    """Jour du mois du dernier dimanche (mars et octobre ont 31 jours)."""
    for j in range(31, 24, -1):
        if time.localtime(time.mktime((an, mois, j, 12, 0, 0, 0, 0)))[6] == 6:
            return j


def heure_locale():
    """Heure de Paris (heure d'ete incluse) a partir de l'horloge UTC de la carte.
    Heure d'ete : du dernier dimanche de mars au dernier dimanche d'octobre,
    changements a 01:00 UTC."""
    t = time.time()
    an = time.localtime(t)[0]
    debut = time.mktime((an, 3, _dernier_dimanche(an, 3), 1, 0, 0, 0, 0))
    fin = time.mktime((an, 10, _dernier_dimanche(an, 10), 1, 0, 0, 0, 0))
    return time.localtime(t + (7200 if debut <= t < fin else 3600))


def maj_heure():
    """Regle l'horloge par NTP au demarrage, puis toutes les 6 heures."""
    global _heure_ok, _synchro_ms
    if ntptime is None:
        return
    if _heure_ok and time.ticks_diff(time.ticks_ms(), _synchro_ms) < 6 * 3600 * 1000:
        return
    try:
        ntptime.timeout = 3
    except Exception:
        pass
    try:
        ntptime.settime()                  # regle l'horloge interne, en UTC
        _heure_ok = True
        _synchro_ms = time.ticks_ms()
    except Exception as e:
        print("NTP:", type(e).__name__, e)


def horloge():
    """Affiche 'jj/mm hh:mm' en haut a droite, seulement quand le texte change."""
    global _horloge_txt
    if _heure_ok:
        t = heure_locale()
        txt = "%02d/%02d %02d:%02d" % (t[2], t[1], t[3], t[4])
    else:
        txt = "--/-- --:--"
    if txt != _horloge_txt:
        lcd.text(txt, X_HORLOGE, Y_HORLOGE, TEXTE, FOND, 2)
        _horloge_txt = txt


# -------------------------------------------------------------- affichage

def temperature(t):
    """Temperature en bas a gauche (t en degres C, ou None si inconnue)."""
    global _temp_txt
    txt = "--" if t is None else "%d" % round(t)
    if txt == _temp_txt:
        return
    lcd.fill_rect(0, 296, 150, 24, FOND)
    lcd.text(txt, 8, Y_HORLOGE, TEXTE, FOND, 2)
    x = 8 + len(txt) * 16 + 2
    # symbole degre dessine a la main : la police 8x8 n'en a pas
    for dx, dy, w, h in ((2, 0, 4, 2), (0, 2, 2, 4), (6, 2, 2, 4), (2, 6, 4, 2)):
        lcd.fill_rect(x + dx, Y_HORLOGE + dy, w, h, TEXTE)
    lcd.text("C", x + 12, Y_HORLOGE, TEXTE, FOND, 2)
    _temp_txt = txt


def disque(cx, cy, r, couleur):
    for dy in range(-r, r + 1):
        h = int((r * r - dy * dy) ** 0.5)
        lcd.fill_rect(cx - h, cy + dy, 2 * h + 1, 1, couleur)


def rect_arrondi(x, y, w, h, couleur):
    lcd.fill_rect(x + 3, y, w - 6, h, couleur)
    lcd.fill_rect(x + 1, y + 1, w - 2, h - 2, couleur)
    lcd.fill_rect(x, y + 3, w, h - 6, couleur)


def efface_corps():
    global _statique
    lcd.fill_rect(0, H_ENTETE, LARGEUR, NB_LIGNES * H_LIGNE, FOND)
    _statique = False
    for i in range(NB_LIGNES):
        _cache[i] = None


def message(txt, couleur):
    """Affiche un message au centre, sans le redessiner s'il y est deja."""
    global _msg
    if _msg == txt:
        return
    efface_corps()
    lcd.text(txt, 8, 140, couleur, FOND, 3)
    _msg = txt


def dessine_statique():
    """Pictogrammes, libelles et filets : dessines une fois par affichage."""
    global _statique
    for i, (_, genre, texte, couleur, fg, libelle, _) in enumerate(LIGNES):
        y = H_ENTETE + i * H_LIGNE
        cy = y + H_LIGNE // 2
        if genre == "bus":
            rect_arrondi(6 + DX, cy - 18, 56, 36, couleur)
            lcd.text(texte, 10 + DX, cy - 12, fg, couleur, 3)
        elif genre == "metro":
            disque(26 + DX, cy, 20, couleur)
            lcd.text(texte, 14 + DX, cy - 12, fg, couleur, 3)
        else:                                  # RER
            rect_arrondi(6 + DX, cy - 20, 40, 40, couleur)
            lcd.text(texte, 14 + DX, cy - 12, fg, couleur, 3)
        if libelle:
            lcd.text(libelle, 72 + DX, cy - 12, TEXTE, FOND, 3)
        lcd.fill_rect(0, y + H_LIGNE - 1, LARGEUR, 1, GRIS_FIN)
        _cache[i] = None
    _statique = True


def boite_minutes(x, cy, m, reel):
    """Carre noir, minutes en jaune (comme sur les ecrans RATP)."""
    rect_arrondi(x, cy - 18, 56, 36, NOIR)
    txt = "-" if m is None else str(min(m, 99))
    lcd.text(txt, x + (56 - 24 * len(txt)) // 2, cy - 12,
             JAUNE_MIN if reel else JAUNE_THEO, NOIR, 3)


def lignes_texte(t, largeur=15):
    """Coupe un texte court en 2 lignes au plus, de `largeur` caracteres."""
    mots, lignes, cur = (t or "").split(), [], ""
    for m in mots:
        if cur and len(cur) + 1 + len(m) > largeur:
            lignes.append(cur)
            cur = m
        else:
            cur = (cur + " " + m) if cur else m
    if cur:
        lignes.append(cur)
    return [l[:largeur] for l in lignes[:2]]


def maj_ligne(i, d):
    """Met a jour minutes, statut et texte de la ligne i (d : dictionnaire du relais ou None)."""
    _, genre, _, _, _, libelle, _ = LIGNES[i]
    d = d or {}
    y = H_ENTETE + i * H_LIGNE
    cy = y + H_LIGNE // 2
    m = list(d.get("m") or [])
    r = list(d.get("r") or [])
    m += [None] * (2 - len(m))
    r += [0] * (2 - len(r))
    statut = d.get("s")
    sans_info = 1 if d.get("x") else 0
    texte = d.get("t") if statut in (1, 2) else None
    non_conf = 1 if d.get("nc") else 0
    contenu = (m[0], r[0], m[1], r[1], statut, sans_info, texte, non_conf)
    if contenu == _cache[i]:
        return
    ancien = _cache[i]
    _cache[i] = contenu

    # minutes (ou "no info" quand le relais n'a pas de donnee fraiche)
    if sans_info:
        if ancien is None or not ancien[5]:
            lcd.fill_rect(348, cy - 20, 132, 40, FOND)
            lcd.text("no info", 360, cy - 8, GRIS_TXT, FOND, 2)
    elif ancien is None or ancien[5]:
        boite_minutes(352, cy, m[0], r[0])
        boite_minutes(416, cy, m[1], r[1])
    else:
        if ancien[:2] != contenu[:2]:
            boite_minutes(352, cy, m[0], r[0])
        if ancien[2:4] != contenu[2:4]:
            boite_minutes(416, cy, m[1], r[1])

    # pastille de statut a gauche + colonne destination (ou texte de la perturbation)
    if ancien is not None and ancien[4] == statut and ancien[6] == texte and ancien[5] == sans_info and ancien[7] == non_conf:
        return
    # horaires en panne (PRIM) et rien d'anormal connu : pastille grise ; ligne pas encore
    # configuree : le statut du trafic suffit, donc verte
    if statut in (1, 2) or (statut == 0 and (not sans_info or non_conf)):
        couleur = STATUT_COULEUR[statut]
    else:
        couleur = STATUT_INCONNU
    disque(14, cy, 8, couleur)
    lcd.fill_rect(72 + DX, cy - 18, 250, 36, FOND)
    if texte:
        ls = lignes_texte(texte)
        y0 = cy - 8 if len(ls) == 1 else cy - 18
        for k, l in enumerate(ls):
            lcd.text(l, 72 + DX, y0 + 19 * k, TEXTE, FOND, 2)
    elif libelle:
        lcd.text(libelle, 72 + DX, cy - 12, TEXTE, FOND, 3)
    elif statut is None:
        lcd.text("Inconnu", 72 + DX, cy - 12, TEXTE, FOND, 3)
    else:
        lcd.text("TOUTES", 72 + DX, cy - 12, TEXTE, FOND, 3)    # ligne sans destination, tout est normal


def voyant(dernier_ok, age_relais):
    """Petit carre en haut a droite : fraicheur de la donnee affichee.
    vert : horaires lus il y a moins d'une minute (70 s : le relais sonde PRIM toutes les 60 s),
    orange jusqu'a 180 s, rouge au-dela (ou jamais de donnee)."""
    if dernier_ok is None:
        c = lcd.RED
    else:
        s = time.ticks_diff(time.ticks_ms(), dernier_ok) // 1000 + age_relais
        c = lcd.GREEN if s < 70 else (lcd.ORANGE if s < 180 else lcd.RED)
    lcd.fill_rect(X_VOYANT, 8, 16, 16, c)


def age_donnee(dernier_ok, age_relais):
    if dernier_ok is None:
        return None
    return time.ticks_diff(time.ticks_ms(), dernier_ok) // 1000 + age_relais


# ---------------------------------------------------------- allumage / veille

def doit_etre_allume():
    """Plage horaire en cours, ou allumage force par le bouton."""
    global _force
    if _force is not None:
        if time.ticks_diff(_force, time.ticks_ms()) > 0:
            return True
        _force = None                      # expire : evite le tour de ticks_ms
    if not _heure_ok:
        return True                        # heure inconnue : mieux vaut allume qu'eteint
    t = heure_locale()
    minute = t[3] * 60 + t[4]
    for (h1, m1), (h2, m2) in FENETRES.get(t[6], ()):
        if h1 * 60 + m1 <= minute < h2 * 60 + m2:
            return True
    return False


def redessine_liste():
    """Repeint l'ecran de la liste (entete, date, voyant, message de chargement)."""
    global _msg, _horloge_txt, _temp_txt, _statique
    _statique = False
    lcd.fill(FOND)
    _msg = None
    _horloge_txt = ""
    _temp_txt = None
    for i in range(NB_LIGNES):
        _cache[i] = None
    lcd.text(TITRE[:26], 8, 8, TEXTE, FOND, 2)
    horloge()
    voyant(_dernier_ok, _age_relais)
    temperature(None)
    message("Chargement...", rgb(120, 120, 120))


def ecran_on():
    global _allume, _page
    _page = None
    lcd.init(landscape=True, bl=False)
    redessine_liste()
    lcd.backlight(True)
    _allume = True


def ecran_off():
    global _allume
    lcd.sleep()
    _allume = False



# ------------------------------------------------------------------ reseau

def lire():
    try:
        r = rq.get(RELAIS, timeout=8)
    except TypeError:                      # ancien urequests : pas de timeout
        r = rq.get(RELAIS)
    try:
        if r.status_code != 200:
            raise OSError("HTTP %d" % r.status_code)
        return r.json()
    finally:
        r.close()


def cycle():
    """Une lecture du relais et la mise a jour de l'ecran."""
    global _msg, _dernier_ok, _age_relais
    try:
        if not wifi.ensure():
            raise OSError("wifi indisponible")

        d = lire()
        _dernier_ok = time.ticks_ms()
        _age_relais = 999 if d.get("age") is None else d.get("age")   # pas de lecture PRIM : rouge
        temperature(d.get("temp"))

        rows = d.get("rows")
        if rows is None:
            message("Relais a mettre a jour", rgb(255, 140, 0))
        elif d.get("err") and not any((r.get("m") or r.get("s") is not None)
                                      for r in rows.values()):
            message("Relais: erreur PRIM", rgb(255, 140, 0))
        else:
            if _msg is not None or not _statique:   # sortie d'un ecran de message
                efface_corps()
                _msg = None
                dessine_statique()
            for i, lg in enumerate(LIGNES):
                maj_ligne(i, rows.get(lg[0]))

    except Exception as e:
        print("Erreur:", type(e).__name__, e)
        s = age_donnee(_dernier_ok, _age_relais)
        if s is None:
            message("Relais injoignable", lcd.RED)
        elif s > 300:                      # donnee trop vieille : ne plus l'afficher
            message("Donnees perimees", lcd.RED)
    voyant(_dernier_ok, _age_relais)
    gc.collect()


def ouvre_detail(i, now):
    """Ouvre la page de la ligne i (appui sur une ligne de la liste)."""
    global _page, _page_fin, _detail
    try:
        if _detail is None:
            import detail as _d
            _detail = _d
        _page = i
        _page_fin = time.ticks_add(now, _detail.DELAI_RETOUR * 1000)
        _detail.ouvrir(sys.modules[__name__], i)
    except Exception as e:
        print("detail:", type(e).__name__, e)
        _page = None
        redessine_liste()


def ferme_detail():
    global _page
    _page = None
    redessine_liste()


def cycle_detail():
    """Lecture du relais pour la page detail ; met aussi a jour le voyant."""
    global _dernier_ok, _age_relais
    A = sys.modules[__name__]
    try:
        if not wifi.ensure():
            raise OSError("wifi indisponible")
        d = _detail.lire(A, LIGNES[_page][0])
        _dernier_ok = time.ticks_ms()
        _age_relais = 999 if d.get("age") is None else d.get("age")
        _detail.dessine(A, d)
    except Exception as e:
        print("Erreur detail:", type(e).__name__, e)
        _detail.erreur(A, "%s %s" % (type(e).__name__, e))
    voyant(_dernier_ok, _age_relais)
    gc.collect()


def ping_demarrage():
    """Un ping healthchecks.io (au demarrage, puis toutes les heures). True si le serveur a repondu 200 (ou desactive).
    HTTPS d'abord, puis HTTP si le TLS echoue ou si la reponse n'est pas 200
    (une redirection 301 n'est pas suivie par la carte : le ping serait perdu)."""
    if not HC_DEMARRAGE:
        return True
    import gc
    for url in (HC_DEMARRAGE, "http://" + HC_DEMARRAGE.split("://", 1)[-1]):
        try:
            gc.collect()
            try:
                r = rq.get(url, timeout=8)
            except TypeError:              # ancien urequests : pas de timeout
                r = rq.get(url)
            code = r.status_code
            r.close()
            print("Ping demarrage:", url.split(":")[0], code)
            if code == 200:
                return True
        except Exception as e:
            print("Ping demarrage:", url.split(":")[0], type(e).__name__, e)
    return False


def valider_maj():
    """La mise a jour est jugee bonne apres 30 s de fonctionnement sans plantage."""
    global _valide
    _valide = True
    try:
        import updater
        updater.valide()
    except ImportError:
        pass                               # lance a la main depuis Thonny


def main():
    global _force, _valide

    bouton = Pin(PIN_BOUTON, Pin.IN, Pin.PULL_UP)
    appuye = False
    if DUREE_DEMARRAGE:
        _force = time.ticks_add(time.ticks_ms(), DUREE_DEMARRAGE * 1000)
    ecran_on()                             # au demarrage : allume le temps de connaitre l'heure
    try:
        wifi.connect()
    except Exception as e:
        print("wifi.connect:", e)

    debut = time.ticks_ms()
    ping_prochain = time.ticks_ms()   # heure du prochain ping healthchecks (tout de suite)
    prochaine_lecture = debut
    prochain_detail = debut
    derniere_seconde = debut
    ntp_essai = debut

    while True:
        try:
            now = time.ticks_ms()

            # bouton : un appui allume 15 min (un nouvel appui relance le compteur)
            v = bouton.value() == 0
            if v and not appuye:
                _force = time.ticks_add(now, DUREE_BOUTON * 1000)
                print("Bouton : allume %d min" % (DUREE_BOUTON // 60))
            appuye = v

            if time.ticks_diff(now, derniere_seconde) >= 1000:
                derniere_seconde = now
                if (not _heure_ok and time.ticks_diff(now, ntp_essai) >= 0) or \
                        (_heure_ok and time.ticks_diff(now, _synchro_ms) >= 6 * 3600 * 1000):
                    ntp_essai = time.ticks_add(now, 30000)   # au plus un essai / 30 s
                    if wifi.ensure():
                        maj_heure()
                if time.ticks_diff(now, ping_prochain) >= 0 and wifi.ensure():
                    # un ping au demarrage, puis un par heure ; en cas d'echec, nouvel essai dans 1 min
                    ok = ping_demarrage()
                    ping_prochain = time.ticks_add(now, (PERIODE_PING if ok else 60) * 1000)
                if not _valide and time.ticks_diff(now, debut) > 30000:
                    valider_maj()
                if _allume:
                    if _page is None:
                        horloge()
                    else:
                        _detail.horloge(A)
                    voyant(_dernier_ok, _age_relais)

            # ecran tactile : un appui allume l'ecran, ouvre la page d'une ligne ou revient
            if touch is not None:
                p = touch.appui()
                if p is not None:
                    if not _allume:
                        _force = time.ticks_add(now, DUREE_BOUTON * 1000)
                        print("Toucher : allume %d min" % (DUREE_BOUTON // 60))
                    elif _page is not None:
                        ferme_detail()
                        prochaine_lecture = now
                    else:
                        i = (p[1] - H_ENTETE) // H_LIGNE
                        if 0 <= i < NB_LIGNES and p[1] >= H_ENTETE and _statique:
                            ouvre_detail(i, now)
                            prochain_detail = now
                            if _force is not None:      # lire la ligne ne doit pas eteindre l'ecran
                                _force = time.ticks_add(now, DUREE_BOUTON * 1000)
            if _page is not None and time.ticks_diff(now, _page_fin) >= 0:
                ferme_detail()                 # retour automatique apres DELAI_RETOUR s
                prochaine_lecture = now

            veut = doit_etre_allume()
            if veut and not _allume:
                ecran_on()
                prochaine_lecture = now
            elif _allume and not veut:
                ecran_off()

            if _allume and _page is not None:
                if time.ticks_diff(now, prochain_detail) >= 0:
                    cycle_detail()
                    prochain_detail = time.ticks_add(time.ticks_ms(), _detail.PERIODE_DETAIL * 1000)
            elif _allume and time.ticks_diff(now, prochaine_lecture) >= 0:
                cycle()
                prochaine_lecture = time.ticks_add(time.ticks_ms(), PERIODE * 1000)
        except Exception as e:
            print("Boucle:", type(e).__name__, e)

        time.sleep_ms(100)


main()
