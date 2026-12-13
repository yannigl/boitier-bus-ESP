# touch.py - ecran tactile resistif XPT2046 de la carte E32R40T (partage le bus SPI de l'ecran)
# Brochage carte : T_CS=33  T_IRQ=36  (SCK=14 MOSI=13 MISO=12 communs avec l'ecran)
#
# Etalonnage (une seule fois, depuis Thonny) :
#     import touch; touch.calibrer()      # touche les 3 croix ; enregistre touch.json
# Verification :
#     import touch; touch.test()          # affiche les coordonnees a chaque appui (Ctrl+C pour sortir)

import json
import time

from machine import Pin

import lcd

CS = 33
IRQ = 36
FICHIER = "touch.json"

_cs = Pin(CS, Pin.OUT, value=1)
_irq = Pin(IRQ, Pin.IN)
_spi = lcd._spi

# calibration par defaut (a remplacer par calibrer()) : x = (rx - X0) * 480 / (X1 - X0)
_cal = {"swap": 0, "x": [300, 3800], "y": [300, 3800], "ok": 0}
_etat = {"appuye": False, "t": 0}


def _charge():
    try:
        with open(FICHIER) as f:
            _cal.update(json.load(f))
    except Exception:
        pass


_charge()


def _mesure(cmd):
    buf = bytearray(3)
    _spi.write_readinto(bytes((cmd, 0, 0)), buf)
    return ((buf[1] << 8) | buf[2]) >> 3


def brut():
    """(rx, ry) bruts 0..4095, ou None si l'ecran n'est pas touche."""
    if _irq.value() != 0:
        return None
    _spi.init(baudrate=1_000_000, polarity=0, phase=0,
              sck=Pin(14), mosi=Pin(13), miso=Pin(12))
    _cs.value(0)
    try:
        xs, ys = [], []
        for _ in range(5):
            ys.append(_mesure(0x90))
            xs.append(_mesure(0xD0))
    finally:
        _cs.value(1)
        _spi.init(baudrate=40_000_000, polarity=0, phase=0,
                  sck=Pin(14), mosi=Pin(13), miso=Pin(12))
    xs.sort()
    ys.sort()
    if xs[4] - xs[0] > 250 or ys[4] - ys[0] > 250 or xs[2] < 50 or ys[2] < 50:
        return None                        # mesure instable : pas un vrai appui
    return xs[2], ys[2]


def vers_ecran(rx, ry):
    """Coordonnees brutes -> pixels (x 0..479, y 0..319), d'apres la calibration."""
    if _cal["swap"]:
        rx, ry = ry, rx
    x0, x1 = _cal["x"]
    y0, y1 = _cal["y"]
    x = (rx - x0) * lcd.WIDTH // (x1 - x0)
    y = (ry - y0) * lcd.HEIGHT // (y1 - y0)
    return max(0, min(lcd.WIDTH - 1, x)), max(0, min(lcd.HEIGHT - 1, y))


def appui():
    """(x, y) une seule fois par appui (au moment du contact), sinon None."""
    p = brut()
    now = time.ticks_ms()
    if p is None:
        if _irq.value() != 0:
            _etat["appuye"] = False
        return None
    if _etat["appuye"] or time.ticks_diff(now, _etat["t"]) < 250:
        return None
    _etat["appuye"] = True
    _etat["t"] = now
    return vers_ecran(*p)


def _attend_appui():
    while True:
        p = brut()
        if p:
            a = p
            time.sleep_ms(150)
            b = brut() or a
            while _irq.value() == 0:       # attend le relachement
                time.sleep_ms(30)
            return (a[0] + b[0]) // 2, (a[1] + b[1]) // 2
        time.sleep_ms(30)


def calibrer():
    """Touche successivement les croix en haut a gauche, haut a droite, bas a gauche."""
    lcd.init(landscape=True)
    pts = ((30, 30), (450, 30), (30, 290))
    mes = []
    for x, y in pts:
        lcd.fill(lcd.WHITE)
        lcd.text("Touche la croix", 120, 150, lcd.BLACK, lcd.WHITE, 2)
        lcd.fill_rect(x - 12, y - 1, 25, 3, lcd.RED)
        lcd.fill_rect(x - 1, y - 12, 3, 25, lcd.RED)
        time.sleep_ms(400)
        mes.append(_attend_appui())
        print("croix", (x, y), "->", mes[-1])
    (ax, ay), (bx, by), (cx, cy) = mes
    swap = abs(by - ay) > abs(bx - ax)     # l'axe X de l'ecran suit l'axe Y du capteur
    if swap:
        ax, ay, bx, by, cx, cy = ay, ax, by, bx, cy, cx
    # raw(x) = ax + (bx - ax) * (px - 30) / 420 ; raw(y) = ay + (cy - ay) * (py - 30) / 260
    px = (bx - ax) / 420.0
    py = (cy - ay) / 260.0
    x0 = int(ax - 30 * px)
    x1 = int(x0 + 480 * px)
    y0 = int(ay - 30 * py)
    y1 = int(y0 + 320 * py)
    _cal.update(swap=1 if swap else 0, x=[x0, x1], y=[y0, y1], ok=1)
    with open(FICHIER, "w") as f:
        json.dump(_cal, f)
    print("calibration enregistree :", _cal)
    lcd.fill(lcd.WHITE)
    lcd.text("Calibration OK", 130, 150, lcd.BLACK, lcd.WHITE, 2)


def test():
    print("touche l'ecran (Ctrl+C pour arreter)")
    while True:
        p = brut()
        if p:
            print("brut", p, "-> ecran", vers_ecran(*p))
            time.sleep_ms(200)
        time.sleep_ms(30)
