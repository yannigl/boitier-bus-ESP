# detail.py - page d'une ligne (appui sur une ligne de l'ecran) : prochains departs dans les
# deux sens, avec la destination de chaque passage. Charge a la demande par app.py.

import time

PERIODE_DETAIL = 10          # secondes entre deux lectures du relais
NB_LIGNES_DETAIL = 8        # departs affiches par sens (le relais en envoie davantage)
DELAI_RETOUR = 45            # secondes sans appui avant le retour a la liste

_ABREV = (("SAINT-", "ST-"), ("SAINT ", "ST "), ("PORTE ", "PTE "), ("CHARLES DE GAULLE", "CDG"),
          ("MARNE LA VALLEE", "MLV"), ("GARE DU NORD", "GARE NORD"), ("GARE DE ", "GARE "),
          (" - ", "-"), (" DE ", " "), (" DU ", " "), (" LA ", " "), (" LE ", " "), (" DES ", " "))
_dernier = None              # derniere donnee dessinee (pour ne redessiner que si elle change)


def court(d):
    """Destination raccourcie pour tenir en 11 caracteres."""
    d = (d or "").upper()
    for a, b in _ABREV:
        d = d.replace(a, b)
    return d[:11]


def _logo(A, i):
    lcd = A.lcd
    _, genre, texte, couleur, fg, _, _ = A.LIGNES[i]
    cy = 22
    if genre == "bus":
        A.rect_arrondi(8, cy - 18, 56, 36, couleur)
        lcd.text(texte, 12, cy - 12, fg, couleur, 3)
    elif genre == "metro":
        A.disque(28, cy, 20, couleur)
        lcd.text(texte, 16, cy - 12, fg, couleur, 3)
    else:
        A.rect_arrondi(8, cy - 20, 40, 40, couleur)
        lcd.text(texte, 16, cy - 12, fg, couleur, 3)
    return 76 if genre != "rer" else 60


NOMS = {"bus": "Bus ", "metro": "Metro ", "rer": "RER "}


def ouvrir(A, i):
    """Dessine le cadre de la page de la ligne i."""
    global _dernier
    lcd = A.lcd
    _dernier = None
    lcd.fill_rect(0, 0, 458, 320, A.FOND)            # tout sauf le voyant (x >= 462)
    lcd.fill_rect(458, 28, 22, 292, A.FOND)
    x = _logo(A, i)
    _, genre, texte, _, _, _, _ = A.LIGNES[i]
    lcd.text(NOMS[genre] + texte, x, 14, A.TEXTE, A.FOND, 2)
    lcd.fill_rect(0, 44, 480, 1, A.GRIS_FIN)
    lcd.fill_rect(239, 46, 1, 234, A.GRIS_FIN)
    lcd.fill_rect(0, 282, 480, 1, A.GRIS_FIN)
    lcd.text("Toucher : retour", 8, 304, A.GRIS_TXT, A.FOND, 1)
    horloge(A, True)


_h_txt = ""


def horloge(A, force=False):
    """Heure courante a la seconde, en bas a droite de la page (heure de la carte)."""
    global _h_txt
    if A._heure_ok:
        t = A.heure_locale()
        txt = "%02d:%02d:%02d" % (t[3], t[4], t[5])
    else:
        txt = "--:--:--"
    if force or txt != _h_txt:
        A.lcd.text(txt, 330, 300, A.TEXTE, A.FOND, 2)
        _h_txt = txt


def lire(A, ident):
    url = A.RELAIS.rsplit("/", 1)[0] + "/ligne?id=" + ident
    try:
        r = A.rq.get(url, timeout=8)
    except TypeError:
        r = A.rq.get(url)
    try:
        if r.status_code != 200:
            raise OSError("HTTP %d" % r.status_code)
        return r.json()
    finally:
        r.close()


def _colonne(A, x0, sens):
    lcd = A.lcd
    lcd.fill_rect(x0, 46, 239, 234, A.FOND)
    nom = (sens.get("n") or "")[:13]
    lcd.text(">" + nom, x0 + 8, 50, A.TEXTE, A.FOND, 2)
    lcd.fill_rect(x0 + 6, 70, 228, 1, A.GRIS_FIN)
    if sens.get("x"):
        lcd.text("no info", x0 + 62, 150, A.GRIS_TXT, A.FOND, 2)
        return
    ps = sens.get("p") or []
    if not ps:
        lcd.text("Aucun depart", x0 + 22, 150, A.GRIS_TXT, A.FOND, 2)
        return
    for k, p in enumerate(ps[:NB_LIGNES_DETAIL]):
        y = 74 + k * 26
        A.rect_arrondi(x0 + 4, y, 134, 23, A.NOIR)
        h = p.get("h")
        if not h:                                   # relais ancien : repli sur les minutes
            h = "%d min" % p.get("m", 0)
        h = str(h)[:8]
        lcd.text(h, x0 + 4 + (134 - 16 * len(h)) // 2, y + 4,
                 A.JAUNE_MIN if p.get("r") else A.JAUNE_THEO, A.NOIR, 2)
        lcd.text(court(p.get("d")), x0 + 144, y + 8, A.TEXTE, A.FOND, 1)
    if len(ps) > NB_LIGNES_DETAIL:
        lcd.text("+%d" % (len(ps) - NB_LIGNES_DETAIL), x0 + 200, 50, A.GRIS_TXT, A.FOND, 2)


def dessine(A, d):
    """Redessine les deux colonnes et le statut si les donnees ont change."""
    global _dernier
    lcd = A.lcd
    if d == _dernier:
        return
    _dernier = d
    sens = d.get("sens") or []
    for k in range(min(2, len(sens))):
        _colonne(A, k * 240, sens[k])
    # statut du trafic : a droite du nom de la ligne
    lcd.fill_rect(200, 4, 256, 36, A.FOND)
    st = d.get("s")
    if st in (1, 2):
        A.disque(214, 22, 8, A.STATUT_COULEUR[st])
        ls = A.lignes_texte(d.get("t") or A.STATUT_TEXTE[st], 14)
        for k, l in enumerate(ls):
            lcd.text(l, 232, 6 + 18 * k if len(ls) > 1 else 14, A.TEXTE, A.FOND, 2)
    elif st == 0:
        A.disque(214, 22, 8, A.STATUT_COULEUR[0])
        lcd.text("Trafic normal", 232, 14, A.TEXTE, A.FOND, 2)


def erreur(A, motif=""):
    """Page sans donnees : dit pourquoi (HTTP 404 = relais pas a jour, sinon reseau)."""
    global _dernier
    _dernier = None
    A.lcd.fill_rect(0, 46, 480, 234, A.FOND)
    A.lcd.text("Pas de donnees", 120, 130, A.lcd.RED, A.FOND, 2)
    A.lcd.text(str(motif)[:28], 16, 170, A.GRIS_TXT, A.FOND, 2)
    if "404" in str(motif):
        A.lcd.text("Redemarrer le relais", 76, 210, A.GRIS_TXT, A.FOND, 2)
