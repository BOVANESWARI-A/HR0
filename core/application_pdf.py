from io import BytesIO
import base64
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from xml.sax.saxutils import escape as xml_escape
from django.http import HttpResponse
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT, TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as pdf_canvas
from reportlab.platypus import (
    Image,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
    KeepTogether,
    PageBreak,
    CondPageBreak,
    Flowable,
)

TEAL = colors.HexColor("#0b7a75")
INK = colors.HexColor("#1f2933")
MUTED = colors.HexColor("#5b6770")
LINE = colors.HexColor("#d9e0e3")
HEADER_BG = colors.HexColor("#eef6f5")
CARD_BG = colors.HexColor("#f8fafb")
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
PAGE_WIDTH = 180 * mm
BODY_PAD = 8 * mm
INNER_WIDTH = PAGE_WIDTH - (2 * BODY_PAD)
LOGO_COL = 32 * mm
CONTENT_COL = INNER_WIDTH - LOGO_COL
IMAGES_DIR = Path(__file__).resolve().parent / "static" / "core" / "assets" / "images"

# OrangeFIN Asia logo from the supplied original InsiteMY form. Kept embedded so
# the InsiteMY PDF does not depend on an extra static-file deployment.

# Venovox logo from the supplied original Corporate Background Screening Consent Form.
def _macro_venovox_logo(max_width=22 * mm, max_height=20 * mm):
    """Load the existing Venovox logo from the project or its image assets."""
    project_dir = Path(__file__).resolve().parent
    candidates = (
        project_dir / "venovox.png",
        IMAGES_DIR / "venovox.png",
        project_dir / "static" / "images" / "venovox.png",
        project_dir / "core" / "static" / "core" / "assets" / "images" / "venovox.png",
    )
    logo_path = next((path for path in candidates if path.is_file()), None)
    if logo_path is None:
        return None
    try:
        from PIL import Image as PilImage
        with PilImage.open(str(logo_path)) as source:
            width, height = source.size
        scale = min(max_width / float(width), max_height / float(height))
        logo = Image(str(logo_path), width=width * scale, height=height * scale)
        logo.hAlign = "CENTER"
        return logo
    except Exception:
        return None

_ORANGEFIN_LOGO_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAYwAAACCCAYAAABVRP+OAAAAAXNSR0IArs4c6QAAAARnQU1BAACxjwv8YQUAAAAJcEhZcwAAIdUA"
    "ACHVAQSctJ0AABa+SURBVHhe7d0LkCVXWQfwSXjlIVhBwrJhM/d2siSymsRkd2cJJiyJRJEskGXndg8bxKhBoKIiCGjFskBegsEC"
    "AZWXWookWIAm4itQIgkmBKJiGYghVREJhGXzmO47Mzu7s4+5ntPzP72nT3/dfbrnzmN3/r+qr3bu+R59Z6fv6XneO0JERERERERE"
    "REREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREREtJz6E2cNdMz8"
    "9pXpvzqQIiIiGhmJo+C+/R973cB26M5PDfq9bh8llZJe9xvmApOEZ+3HMhERHW/0Rr//xt8bzD/87cHcFz+ZbvzqS4sTkS5lLhKu"
    "I/unFi4eve57UUpERGtVEgVfTC8YuzfiMpE397n38VtaRES0oOwrDM3kUEpERMeCR3ad8VNmA7cjiTrXo6S1bN7uZw2O3PP5wfTb"
    "Xnr0GFH3RpQREdFq9tCOkVOyzbskUNpKNifqTunbU1Fw6Z7x0SBNEhHR6iNt/slE91+zDb0ueh2v34ay2f1YIiKi1SoOu4/gRwaD"
    "OAz+B8sj/ajzVntDL4u01rnto01PmX/fPPIEvElEREtBb9ZGHAXzWE7ZG3pZoDQ1GW54npRLJjq32+tuoKwVM8M4+C8fX/RMIiJy"
    "JFF3Sm+yc7f/9WA6CnpYTiVh96DZjMsCpQVSbVWgrRXdL1nsXCIissRh5yq8mTPYsb7yh9woE6nkCVJP/+pzBkf++/ODuU+/o5hT"
    "8eD4U56KEY3o3jI6hzIiIloK9kYbh6O7kijYjZuVkvENTzUXABNV+ldvzNViTGNlx1nMTCIiqqE32b3R6WfjZiNm40/j5dUXC8Pu"
    "iaPgrRjVmJkx/c5dg/7us9O39bfVkCYiomF6ZPyMc/VGi5uNJL1gxmzaOpqw+2L+/QUR0eqnN2y82Zi96e9732txKfBj90rx4PiG"
    "k3EYIiJaafFEcFhvzrjp5dvbR04yfXYc+totuBTUs/v005vruUnYebe9bkd6YCIiGr50o335wvf0sVRgb8gmkitHT0M6R3+2L9W7"
    "4cvuwSEKpsLRN9t1UsRR9yaUExFRU/1XXZBuyvMH9+vnaZrGco60+R6N7jtRNtKPgtjNI5X6wYufvs7OHU72pseuYtc/tGP90zCq"
    "lF1fFlNhcC3KiYjIh948Df02ljNT48843d5ofSKJuofQLpJ65ufncS8WzB/YV6iJo84nMKKU21MXaCMioipxdOZvYn8eHPnevQub"
    "aNj9JNIjM2HnRfbmapufmczWTSS9bojWWm5vXaCt0lTY/VOptyriKNiDdiIiKjP1hu3p5n9kblbcTE0c+Nv3pnUuuyaO1nUx1ovd"
    "WxdoqSX1+gTaiYhI8v3xZ5w+9SvPGUy/fntu0+xH3T+yN1NdU8auQ7sXu68fdX5Wrz28c3R9HI5elBYodg2Watk9TSIJu42fbp2I"
    "aM2Yf+HIkxY2y853sZSxN9Mqdh1aayVh/ofiWBY1nW3PbRoYQURETWQb6e6NuDTI7A1XB9pz+mHwgMnHzjPboqSUqUui4DYsVXqo"
    "5skQqwIjiIioCbOJTr12Gy4NRfZmm4so+Gg/7DxHzFkxPfH0dThcKbseS7XsniaBdiJavU547nOfOzCBNVpJ/fFu+jxRJiR2PonO"
    "SuzbTWLyZc/o4LCiOOq+y9RiyYt9DJ9A27IYGxt7jrJzwwY+jQlRE/bFYqUuGtu2bftdc2z19i4sr13JRFB4be75I4cH8/unc2sm"
    "0KZfSOkPpHxdoL2UqRv0Rp6IJS/2MSoj6iRoWRLqpHqVfYKXBcppFZE+Tk3i4osv/jZGeW12Us3WrVu3IF1K6kNqKKT5JjZt2tTo"
    "cdmW+iTrE9Lx1SdgF6BkSamP5b36eOrfg+pj8jx13J+z7sNLUbb2iJtqSaAlFYfBXVJNXeg/DMQIkV2LJW/9Xuduu9+NOBxdsr/2"
    "VheK880J5RvqZMy99C2tLOlj1CSGccHQgXSpNj0+1CY9Jc2WAi1LRv1f3iIdd8uWLVtRsmTUcdKLBW4W6Jx6vD8fN9eOqbBzv7Sx"
    "FiLsPoCWjFjnGRgh8q2rYs+Io+BRLC8Z9UA7ZE7oNoExtMKkj02TGNYFQ835AUpEUg9SrUkz6wKtS2YljqmZ47jHNuua/faaEEfd"
    "N5lNORnfsNHeZO1Iix1x2LlMqvUNjBFNjne+4FNXJo46z/c9lqYKTrTrk4Z/Ca4uFofdk6pNYBytIOnj0iSGdcHQgRJR0/o60jzf"
    "wIgloR5bJy/XsQz1MdyjvnqY0m+7x3XfHhsbuxQ3j32T6jPrsg0zfum6rpTrh51f74fBf5rNE8sFJt8mHhsfvRJjRPMv+ZEn2/Vx"
    "r3PNZO+0H0a6knm/TGC5kl1vB9KV1An9FXNSlUTu+9HqZPyuUJMFymiFSB8T9TF+wDfURpP9Org0C6mMVGMHygqa1NZR9/tqaZ4J"
    "/X6p83aflDOBUccF/f5ccskl55i33UiLFHWx+Kq6nX2CcEyzn0AQSzl6PR5fV/oKdnWbpsm3jWQiOIxROeqrnoelejtQWjDT6/yE"
    "T53N1Opn7bX5znBPJhNIl1IPwG9KferBKf6/DMP27dtPEo75f0i3pu7ztSpuV+/T32CpFTXj+/Z9W+z/hb4/9jzM/ArSIrdeB1KN"
    "+cySauxQFyDxV9GlWqQak2bpQDpHbZL/5lu7UtTH+DPu/VNrr0S6Fnoutt7W/enPdtICUOfXo2rt+Lhg6M3ObHxYyqSbYRT8L26K"
    "6jbMyV67H3hLoeepr2x+Q8qVRRIG+9M7AnEY/KGdx3ItUy/R61PjnZ0oLTAnkxtI11IPvst8+vWaOjmzE/Oiiy661O2xA2UZvelI"
    "dW6gPKVvqwfJ23EzpdfU/bhXv33++eefave6oY45mTZ5kPrdQGlKWrPZfVWB8hzfOh8+s6QaN1Ca41vn4cSms9R58UCTHqm2LNTs"
    "3LNeSzVIFUi1bqj5v4RyXb9Xr+FmRtV8y6ybPv22Ovfn7Xr9tnoMHx8vG409r7B5xlHwFZ8N1WykuCkyNY2i17lGXG8Z0v1I75wn"
    "0yPp/+KPVc4zJ5MdSHlTJ6H4pT7SKXvNrimLtAnUyX+3VFMWuse8rXoLFwys/5d5uy7QKjr33HOfLPWUhTrutfZtjMmx8z6BtoxP"
    "jS+fWVKNG/pjiPKMVIdUI+rC/p02c9weqW/z5s1XSHVVod7XVhcMqa4q1EY/bt7GiByz7tZYbz++rPeYk/Q6t+sNb/amtxfeId9N"
    "1adOf5Zv6nwCbal4/JmXSzUmJEemHxVr7cB4b4+On3mF7pNMv+HS0pnqgfY6czKZUJv/+5BuxJ2jA6mUlK8KtOmLxbulvG+ofvGC"
    "0TTQXiDVNgmMyUg1PoH2VF2+CZ9ZUo0UKM/41PhoO8enT6qpizYXDKmmSWBMjnp8v7Usp/8OBbkTFlaOcdIGqt7I/SaQnZOYmodf"
    "dtazsFRgz6oLtBS4dYe+mV7rKrk9JjCyMdPv0mtJ1P06ynLsE84EUo1JX2UglXJzdYG2RT+QhnXBUO9f4fu8Ul3TwKiUOsaMVOMT"
    "GJGS8lWBNpFPfVlN2bpRl/fVdk5dn9pwW/2aedMLhqqPpZomgVEF6n14vqlRx7lbnWPZzx3VVyhPQdmxb88VI6eqz/5ncDNlNkU3"
    "kC6Iw2CXzsdRcB+Wctw5UiRRMItykVs/9caF1+rw4fZiZGtmzv6b3jY4eNfnaueaE8cOpBpTJ9+GqlluzoQ6ib+BkgKpXgfSOVKd"
    "Dt8LBtIp9aD6nboa9f5eUFdjqHnp942lQElKyqve7GWENakGqYxUUxVoE/nUl9WUrRt1eV9t59T11eV91c2R8vqvspHOqHPhOqlW"
    "B0oqqcfCnTpw8/hmNj8pUFIw2DTyxLKaOOoe8plRx56ho4kD//jhXC9GLop+5UHfmW1PvDJVs9ycm5c07ZHqfS4YSOWoz8xe4tbp"
    "H5IjPZT7pgNp/WDe7ebUBvF3SKfcvI5Nmzb9ENIZqa4q0Cbyqa+qaZtrou2cuj43pz4e70KqEXeODqRG1IXhNW5OfTLyJqQL1H34"
    "BbdeB9KkPbrzmRvsTdANlImkmnhXsz+KK5OEoy+w5/SvfhYuBf7s/iTq/BZGL4thn3hVs9ycm5e49eqBVPkHRmrTfYHbU3fBUA/Y"
    "q5EqcGvVg/X3kZJytS9m5fboQKoyp0l5dd//DOkcqbYq0Cbyqa+qURfe9Ld47FAfk/Spbdx1HWlTQ23n1PVJeXXfr1bv0yVuqPXS"
    "J+WU5iDV6r636VlT7E1VCpSJTI1+dTq7x8TgLSMnorSxJAq+bs+au/0mXAb82f06MHpZDPPEUxvmX1TNcnPqQfYipEq5PViu5PbU"
    "XTCwLHJr1fv4TaSkOY9byJRze9CXqsqp96FwIVT3ZQ7pAre2LtAm8qmvqynLl6031XZOXZ/6P9Z/o1CoqQp1Xv8z2jNSHVKt7rs6"
    "xp1Ne9YUd1N1A2Uiqd6N6fCZl6G8EXfOoa/fisuAP3cGRi8L9YD4gXDiPX4h24w7B7Mybq7ugqE2yYvcHqQquT3LeMGo5fbYfW1z"
    "kqb1VXxm1dWoj/U2qUYKtDQizWkbGJmRaupCvbveP/SuypXRj52mPWuKu6m6gbIC/Yd9Ur0Uk7tGd6DNWxJ29tozZq5/ES4D/ux+"
    "HRi9bNwTr83Jt379+lPq5ri5uguG5vZguZLbs1wXjLGxsU1IlXJ7dCBVmitbr9Kmp4zPrLY1UqC8EWlO28BIW+7Fj3wDvamqfFWu"
    "jDoPZ5v2rCnupmrHVBi8H2U5/bDzaam+KtDqLQ67f+/OaGL+wEyuN35Z5yqMXjbuiadDbbKFZ/WtIs248MILNyKdcvNtLhiq50+Q"
    "EqkH0sfdnuW6YOhASrR58+YnVPVIOXW8I+4ayiu5Pb59Ep9ZPjWaVOcGShuR5rQNjCxQ51HhjwPrAq2V/z9VuTJtetYUe1N1AyUF"
    "Uq1PoL3Sg+MjJ0u9OubnDuByUM/txfhlpZ+XXzoBfS8aUq8OpDNuvs0FQwdSIql+mS8YpT/HkOp1IK03pI1S3g77N6JUffpke7iZ"
    "4/aV1fnwmeVTo0l1bqC0EWlO28DIxqpmVeW2bt0aujn1sf0+0gXqHNzj1utAmjR3Y82i1/0rlOQU6nZvxBadV6hTgREFU+HoT0r1"
    "UviQ+vSTFuJwy0o6AU2oE/RHUZaj1uekeh0oyXFrfC4Y6oEj/uEU0hn11cwZUp2OpbpgqLcvdPOouRwlRuW3NFCTkvIm1PuR/UaU"
    "Osbn7RyWM3aurMaXzyyfGkOqtQNljUhzVDzmEYU+jGysalZVTpPy6vGRe545TaozgRLSpM1VB9IFbl0Vt7Z/1RnpUwJr/ajznULe"
    "ieldwfnS+uFv3YEjFEn1diTjwRjuwrKRTsI2oTa2mzEyx63zuWBobl/TWKoLhubm2wRGpcas5wZqGhiRqss34TPLp8ZQH4/rpXoT"
    "KGuk7Zy6PinvG+pcyZ71WMojlVL/Jw9LNU0Co8jQf3Etba5I59j5OjPvuSY3zydwmMxkL7hVqjOx7z27B/1XXyDmdEyGwaS0jvEF"
    "9h8dJrtHT8PyokknYpNQJ/79GFXg1vpeMFTdL7u9TWIpLxiaW9M0MCYj1fgE2lN1+SZ8ZvnU2KR6EyhppO2cuj4p7xsYkarLa1JN"
    "k8AYksRh95/sjVVHHAV7kt7Zm911H26PG5MTo5/CoUvFve5BqbcukrDzUYwYSXZu2Orm47CTvcylm7MDJYsmnYw+oTbm7Rghcut9"
    "Lxia2qjf5fZXhe4xby/1BcM8iVvbwJgcqa4q0JbxqfHlM8unxpE+S6oUyDfSdk5dn5T3ifPOOy/3SZxUg1SOVFcW6vFzm/2tWIyg"
    "KtLGmYuffzYuCdWKvUHtBUKSRGf+dHFWeehX5UNrTj8K9kn1dYH2Rdu8efPT7JOzKtSGPI22Sm5fkwuG4c5wQ92XT6M0hbUlvWAY"
    "bq1voL1gy5YtPy7VO3ETynOEutbnhs8snxqX+r8Un18L6Ubazqnrk/J1gdYc3zpNna+FF05yA6Up9f+YPmElbpKPftR9o7SB6vBh"
    "1ydqs8bY1pKw+xZ7phuTvdHrUFpJ6p392Otxr4+y82gdGnUC3+yesDrUZzcdlCw7dZ+22/dFX+CQWnFjY2OBfd/UA/rDel39W3gq"
    "efcz0TLq/f1L06MutPd1Op2TkKLjlP7KVZ0zXzIfd3VefQApGiZ789Thw66f3rnu6Ri1aP2w810zd3K8W/ktmzJJ1LnHzJj9SPFi"
    "YZgatNEqYx74diBFRMOSTIzeHIfdvbhZK3ZeDa9O/xXnZrU6MGYohjG3H51xjplRZf7IkbQmCYNb0EorQH1WeLmK61RsVV8ZfEi6"
    "UOhQuVvRQkTDMBmN7jCbpQ4s17J7dJSZn53K1enAiKEYxtzJ6KyvmRl1dE0SdXPPY0PLS10o/ly6QLiBciIaFr0B6qfPMJshlmuZ"
    "DdYO1+wfX1eoQfvQDGN2P+x+yMyok9ZFwWNopRXgc8FAKRENk71J6teawHItVXiC2WR9Ix7v/gPah8bMTsLRX8VSY4PtIyeZOVUO"
    "3nPbwrF6Z4ZopRVQdcFQuYMoI6JhszfJ2fe/ptFnZuoz7Y+ajbY2oq7Xr4Y2kUSdA2Y+llqz72uZYR2LFqfsgoE0ES0Ve4Nssxma"
    "TbQuUO4lDkevdfsf2rH+FKQzdh5LrU1P5J9+ZH5uP/5XBoO5Oz6brU/1Ot9CCxHR2pJuhK989mB+fuE3gLDspb+ru81spD6BtlJx"
    "2Pmg1GfH/AtHnoTyoV4wtCQMbrBnSoFSIqK1yWyGk73uI1jykm2k0dEnE3Q9OL4h9zTlWC6IrW8v+YS6uGRPE4IRQ2Mfx0Tbv/Eg"
    "Ijru7O2dnr0OgA+1S2c/9MZSKftV86YmRl+F5Uzf4yuLqsAYIiJajcxmnUSdL2Opkr3B73nFulOxnLJzTeOxsPszGENERKuR2bBx"
    "04u90WNpJI6C++z1poExRES0Ggx6I4+TNuskCr6HEm/5/s719u02gbFERLQaSBu1DqQbk2a1DYwkIqKVFofBfrM5z37kzYOZt41n"
    "m/WeF48GKGvMzFhsYBwREa00szG7hrFh9yc6iZnTNjCqVNN6IiJqSW+ysx94LS4TecPYgPth9x32ht40MKZAv5ysVK9D5Upf1Y2I"
    "iFrSG+zcF27EJSJP55Kou+jN197Mm0QSdl+NETn261sc/s49uLeDwaEv35j1DvNFnIiISDEbrESvJ2Ewg9LW+lHwH+Y4TQLtBSY/"
    "P7cP9/Sog3cefV4olBMR0bDozVWi15OJ4F6ULYrZxH0DbSJTU8ZnBhERtWA22MP3fxVb7tJsuvFEcNjMrQp10BPQIsrqSpg8yomI"
    "aJjMJusG0kMlHccESiqZWsmBz97QaBYREbXQj7pTZrNtuuEmYfCltr1N9a+yfuhtfVU0+6Ffy44/7zyfFRERrQJmk3ZjKjrrPpQM"
    "Xdw7+geHbiRh5waUERHRamE/D5XNrMVh5zKUDl1y1Zlnm+OYQIqIiFYb/fTneqOWcBMnIqJM0uu+t+yCcfCOT/GCQURER+mLwr4P"
    "Fp9e5OBdn+EFg4iIjtIXBR3zB/fjUrHArKOMiIio/Del4jA4ghIiIqIF/bB7d+6CEXUSpIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiI"
    "iIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiOISMj/w+lInCr02IIUQAAAABJRU5E"
    "rkJggg=="
)


def _text(value, fallback="—"):
    if value is None:
        return fallback
    text = str(value).strip()
    return text if text else fallback


def _escape(value):
    return (
        _text(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br/>")
    )


FILE_LABELS = {
    "personality_test_result": "Personality Test Result",
    "updated_resume": "Updated Resume",
    "identity_document": "MyKad/NRIC/Passport",
    "academic_certificate": "Academic Certificate",
    "payslips": "Pay Slip",
    "payslip": "Pay Slip",
    "payslip_1": "Pay Slip 1",
    "payslip_2": "Pay Slip 2",
    "payslip_3": "Pay Slip 3",
    "applicant_signature": "Applicant's Signatory",
    "pdpa_signature": "PDPA Consent Signatory",
    "macro_doc_1_1": "Passport Size Photo",
    "macro_doc_5_1": "Candidate's Signature",
}


def _pretty_field(name):
    key = (name or "").strip()
    if key in FILE_LABELS:
        return FILE_LABELS[key]
    return _text(key, "Document").replace("_", " ").title()


def _hr_view(ctx):
    """Office Use Only is included only in an explicitly HR/admin PDF."""
    if not isinstance(ctx, dict):
        return False
    role = str(ctx.get("role") or ctx.get("user_role") or ctx.get("request_role") or "").strip().lower()
    return role in {"hr", "human resources", "administration", "admin", "administrator"} or bool(
        ctx.get("is_hr") or ctx.get("is_admin") or ctx.get("hr_view")
    )


def _styles():
    base = getSampleStyleSheet()
    return {
        "brand": ParagraphStyle(
            "PdfBrand",
            parent=base["Title"],
            fontSize=16,
            textColor=TEAL,
            spaceAfter=2,
            alignment=TA_LEFT,
            leading=20,
        ),
        "subtitle": ParagraphStyle(
            "PdfSubtitle",
            parent=base["Normal"],
            fontSize=11,
            textColor=INK,
            spaceAfter=2,
            leading=14,
        ),
        "meta": ParagraphStyle(
            "PdfMeta",
            parent=base["Normal"],
            fontSize=9,
            textColor=MUTED,
            spaceAfter=8,
            leading=12,
        ),
        "section": ParagraphStyle(
            "PdfSection",
            parent=base["Heading2"],
            fontSize=11,
            textColor=TEAL,
            spaceBefore=0,
            spaceAfter=0,
            leading=14,
        ),
        "label": ParagraphStyle(
            "PdfLabel",
            parent=base["Normal"],
            fontSize=7.5,
            textColor=TEAL,
            leading=10,
            spaceAfter=1,
            fontName="Helvetica-Bold",
        ),
        "value": ParagraphStyle(
            "PdfValue",
            parent=base["Normal"],
            fontSize=9,
            textColor=INK,
            leading=12,
        ),
        "body": ParagraphStyle(
            "PdfBody",
            parent=base["Normal"],
            fontSize=8.5,
            textColor=INK,
            leading=12,
            spaceAfter=4,
        ),
        "muted": ParagraphStyle(
            "PdfMuted",
            parent=base["Normal"],
            fontSize=8,
            textColor=MUTED,
            leading=11,
        ),
        "banner": ParagraphStyle(
            "PdfBanner",
            parent=base["Normal"],
            fontSize=8,
            textColor=MUTED,
            leading=11,
        ),
        "table_head": ParagraphStyle(
            "PdfTableHead",
            parent=base["Normal"],
            fontSize=8,
            textColor=colors.white,
            fontName="Helvetica-Bold",
            leading=11,
        ),
    }


def _empty():
    return Paragraph("&nbsp;", ParagraphStyle("PdfEmpty", fontSize=1, leading=1))


def _field(styles, label, value):
    return Paragraph(
        f'<font name="Helvetica-Bold" size="7.5" color="#0b7a75">{_escape(label).upper()}</font><br/>{_escape(value)}',
        styles["value"],
    )


def _orangefin_logo_flowable(max_width=36 * mm, max_height=12 * mm):
    """Return the OrangeFIN Asia logo embedded from the original InsiteMY form."""
    try:
        data = base64.b64decode(_ORANGEFIN_LOGO_B64)
        from PIL import Image as PilImage
        with PilImage.open(BytesIO(data)) as image:
            width, height = image.size
        scale = min(max_width / float(width), max_height / float(height))
        logo = Image(BytesIO(data), width=width * scale, height=height * scale)
        logo.hAlign = "RIGHT"
        return logo
    except Exception:
        return None


def _static_image(filename, max_width=32 * mm, max_height=32 * mm):
    if not filename:
        return None
    path = IMAGES_DIR / filename
    if not path.exists():
        try:
            from django.contrib.staticfiles import finders

            found = finders.find(f"core/assets/images/{filename}")
            path = Path(found) if found else None
        except Exception:
            path = None
    if not path or not Path(path).exists():
        return None
    try:
        return _scaled_image(str(path), max_width, max_height)
    except Exception:
        return None
def _field_grid(styles, items, columns=3, width=CONTENT_COL):
    if not items:
        return Spacer(1, 1)

    col_width = width / columns

    cells = [
        _field(styles, label, value)
        for label, value in items
    ]

    while len(cells) % columns:
        cells.append(_empty())

    rows = [
        cells[index:index + columns]
        for index in range(0, len(cells), columns)
    ]

    table = Table(
        rows,
        colWidths=[col_width] * columns,
        splitByRow=1,
        repeatRows=0,
    )

    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("BACKGROUND", (0, 0), (-1, -1), colors.white),
    ]))

    return table


class _TecForteSkillIcon(Flowable):
    """Self-contained category pictogram so every TecForte G section has an icon."""
    def __init__(self, category, width=30 * mm, height=30 * mm):
        super().__init__()
        self.category = category
        self.width = width
        self.height = height

    def draw(self):
        c = self.canv
        w, h = self.width, self.height
        teal = colors.HexColor("#0b7a75")
        blue = colors.HexColor("#1f5b85")
        pale = colors.HexColor("#e8f4f3")
        c.saveState()
        c.setLineWidth(1.8)
        c.setStrokeColor(teal)
        c.setFillColor(pale)
        c.roundRect(2, 2, w-4, h-4, 7, stroke=1, fill=1)
        cx, cy = w/2, h/2
        kind = self.category
        if kind == "Database":
            c.setFillColor(colors.white); c.setStrokeColor(blue)
            c.ellipse(cx-8*mm, cy+3*mm, cx+8*mm, cy+7*mm, stroke=1, fill=1)
            c.rect(cx-8*mm, cy-6*mm, 16*mm, 10*mm, stroke=1, fill=1)
            c.ellipse(cx-8*mm, cy-8*mm, cx+8*mm, cy-4*mm, stroke=1, fill=1)
            c.line(cx-8*mm, cy+5*mm, cx-8*mm, cy-6*mm); c.line(cx+8*mm, cy+5*mm, cx+8*mm, cy-6*mm)
        elif kind == "Programming":
            c.setFont("Helvetica-Bold", 25); c.setFillColor(blue)
            c.drawCentredString(cx, cy-4*mm, "</>")
        elif kind == "Operating Systems":
            c.setFillColor(colors.white); c.setStrokeColor(blue)
            c.roundRect(cx-10*mm, cy-6*mm, 20*mm, 14*mm, 2, stroke=1, fill=1)
            c.line(cx, cy-6*mm, cx, cy-9*mm); c.line(cx-6*mm, cy-9*mm, cx+6*mm, cy-9*mm)
            c.line(cx-7*mm, cy+3*mm, cx+7*mm, cy+3*mm)
        elif kind == "Security Tools":
            path = c.beginPath(); path.moveTo(cx, cy+10*mm); path.lineTo(cx+9*mm, cy+6*mm); path.lineTo(cx+7*mm, cy-4*mm); path.lineTo(cx, cy-10*mm); path.lineTo(cx-7*mm, cy-4*mm); path.lineTo(cx-9*mm, cy+6*mm); path.close()
            c.setFillColor(colors.white); c.setStrokeColor(blue); c.drawPath(path, stroke=1, fill=1)
            c.setStrokeColor(teal); c.line(cx-4*mm, cy, cx-1*mm, cy-3*mm); c.line(cx-1*mm, cy-3*mm, cx+5*mm, cy+4*mm)
        elif kind == "Network Components":
            pts=[(cx,cy+8*mm),(cx-9*mm,cy-6*mm),(cx+9*mm,cy-6*mm),(cx,cy)]
            c.setStrokeColor(blue)
            for a,b in ((0,1),(0,2),(1,2),(3,0),(3,1),(3,2)):
                c.line(*pts[a],*pts[b])
            c.setFillColor(colors.white)
            for x,y in pts: c.circle(x,y,2.6*mm,stroke=1,fill=1)
        elif kind == "Server Brands":
            c.setFillColor(colors.white); c.setStrokeColor(blue)
            for y in (cy+4*mm,cy-2*mm,cy-8*mm):
                c.roundRect(cx-9*mm,y,18*mm,5*mm,1.5,stroke=1,fill=1)
                c.circle(cx+6*mm,y+2.5*mm,0.8*mm,stroke=1,fill=1)
        else:  # Other Hardware
            c.setFillColor(colors.white); c.setStrokeColor(blue)
            c.roundRect(cx-7*mm,cy-7*mm,14*mm,14*mm,2,stroke=1,fill=1)
            for off in (-4*mm,0,4*mm):
                c.line(cx-10*mm,cy+off,cx-7*mm,cy+off)
                c.line(cx+7*mm,cy+off,cx+10*mm,cy+off)
                c.line(cx+off,cy-10*mm,cx+off,cy-7*mm)
                c.line(cx+off,cy+7*mm,cx+off,cy+10*mm)
        c.restoreState()


def _section(styles, title, *flowables, logo=None, top_logo=None, logo_width=32 * mm, logo_height=32 * mm, compact=False):
    header = Table(
        [[Paragraph(_escape(title), styles["section"])]],
        colWidths=[PAGE_WIDTH],
    )
    header.keepWithNext = True
    header_pad_x = 6 if compact else 8
    header_pad_y = 4 if compact else 6
    header.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), HEADER_BG),
        ("LEFTPADDING", (0, 0), (-1, -1), header_pad_x),
        ("RIGHTPADDING", (0, 0), (-1, -1), header_pad_x),
        ("TOPPADDING", (0, 0), (-1, -1), header_pad_y),
        ("BOTTOMPADDING", (0, 0), (-1, -1), header_pad_y),
        ("BOX", (0, 0), (-1, -1), 0.4, LINE),
    ]))
    body_content = []
    for item in flowables:
        if item is None:
            continue
        if isinstance(item, (list, tuple)):
            body_content.extend([[sub] for sub in item if sub is not None])
        else:
            body_content.append([item])
    if not body_content:
        body_content = [[Spacer(1, 2)]]
    content_width = CONTENT_COL if logo else INNER_WIDTH
    content = Table(body_content, colWidths=[content_width], splitByRow=1)
    content.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2 if compact else 4),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    logo_img = logo if isinstance(logo, Flowable) else _static_image(logo, logo_width, logo_height)
    banner_logo = _static_image(top_logo, 120 * mm, 18 * mm) if top_logo else None
    parts = []
    if banner_logo:
        parts.append(banner_logo)
    if logo_img:
        pair = Table([[logo_img, content]], colWidths=[LOGO_COL, CONTENT_COL])
        pair.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (0, 0), 8),
            ("RIGHTPADDING", (1, 0), (1, 0), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        parts.append(pair)
    else:
        parts.append(content)
    inner = Table([[part] for part in parts], colWidths=[INNER_WIDTH])
    inner.setStyle(TableStyle([
        ("ALIGN", (0, 0), (-1, 0), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
    ]))
    body = Table([[inner]], colWidths=[PAGE_WIDTH])
    body_pad = 5 * mm if compact else BODY_PAD
    body_vpad = 5 if compact else 8
    body.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
        ("BOX", (0, 0), (-1, -1), 0.4, LINE),
        ("LEFTPADDING", (0, 0), (-1, -1), body_pad),
        ("RIGHTPADDING", (0, 0), (-1, -1), body_pad),
        ("TOPPADDING", (0, 0), (-1, -1), body_vpad),
        ("BOTTOMPADDING", (0, 0), (-1, -1), body_vpad),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return [header, body, Spacer(1, 4 if compact else 8)]


def _banner(styles, text, width=CONTENT_COL):
    table = Table(
        [[Paragraph(_escape(text), styles["banner"])]],
        colWidths=[width],
    )
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#edf1f3")),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def _qa(styles, question, answer):
    return [
        Paragraph(question, styles["body"]),
        Paragraph(_escape(answer), styles["value"]),
        Spacer(1, 4),
    ]


def _uploaded_path(uploaded):
    if not uploaded or not getattr(uploaded, "file", None):
        return ""
    try:
        path = uploaded.file.path
    except Exception:
        return ""
    return path if path and Path(path).exists() else ""


def _uploaded_bytes(uploaded):
    """Read an ApplicationFile through Django storage, including non-local storage."""
    if not uploaded or not getattr(uploaded, "file", None):
        return b""
    try:
        uploaded.file.open("rb")
        try:
            return uploaded.file.read()
        finally:
            uploaded.file.close()
    except Exception:
        try:
            storage = getattr(uploaded.file, "storage", None)
            name = getattr(uploaded.file, "name", "")
            if storage and name and storage.exists(name):
                with storage.open(name, "rb") as handle:
                    return handle.read()
        except Exception:
            pass
    return b""


def _uploaded_name(uploaded):
    if not uploaded or not getattr(uploaded, "file", None):
        return ""
    return Path(getattr(uploaded.file, "name", "") or "").name


class _FixedLogo(Flowable):
    """ReportLab flowable with a hard layout box for company logos.

    ReportLab must never use the source image pixel dimensions to calculate
    the table row height.  The flowable reports only its fixed box size and
    draws the source image proportionally inside that box.
    """
    def __init__(self, path, max_width, max_height):
        super().__init__()
        from PIL import Image as PilImage

        self.path = str(path)
        self.max_width = float(max_width)
        self.max_height = float(max_height)
        with PilImage.open(self.path) as image:
            width, height = image.size
        if not width or not height:
            raise ValueError("Invalid image size")
        scale = min(self.max_width / float(width), self.max_height / float(height))
        self.draw_width = width * scale
        self.draw_height = height * scale
        self.width = self.max_width
        self.height = self.max_height

    def wrap(self, availWidth, availHeight):
        return min(self.width, availWidth), self.height

    def draw(self):
        x = (self.width - self.draw_width) / 2.0
        y = self.height - self.draw_height
        self.canv.drawImage(
            ImageReader(self.path),
            x, y,
            width=self.draw_width,
            height=self.draw_height,
            preserveAspectRatio=True,
            mask="auto",
        )

def _scaled_image(path, max_width, max_height):
    return _FixedLogo(path, max_width, max_height)


def _macro_signature_flowable(styles, value, max_width=48 * mm, max_height=18 * mm):
    """Render a MacroKiosk signature saved as an image data URI."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(
        r"data:image/(png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=\s]+)",
        value.strip(),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    try:
        raw = base64.b64decode(re.sub(r"\s+", "", match.group(2)), validate=True)
        from PIL import Image as PILImage
        with PILImage.open(BytesIO(raw)) as source:
            source.load()
            image = source.convert("RGBA")
            width, height = image.size
            output = BytesIO()
            image.save(output, format="PNG")
        if not width or not height:
            return None
        scale = min(max_width / float(width), max_height / float(height))
        output.seek(0)
        flowable = Image(output, width=width * scale, height=height * scale)
        flowable.hAlign = "LEFT"
        return flowable
    except Exception:
        return None


def _file_flowable(styles, uploaded, max_width=70 * mm, max_height=40 * mm):
    if not uploaded or not getattr(uploaded, "file", None):
        return Paragraph("No file uploaded", styles["muted"])
    path = _uploaded_path(uploaded)
    name = _uploaded_name(uploaded)
    ext = Path(name).suffix.lower()
    if path and ext in IMAGE_EXTS:
        try:
            return _scaled_image(path, max_width, max_height)
        except Exception:
            pass
    label = _pretty_field(getattr(uploaded, "field_name", "") or "Document")
    kind = ext.replace(".", "").upper() or "FILE"
    return Paragraph(
        f"{_escape(label)}: {_escape(name or 'Uploaded file')} ({_escape(kind)})",
        styles["muted"],
    )


def _nevigate_photo_flowable(uploaded, max_width=27 * mm, max_height=35 * mm):
    """Build the Nevigate header photo directly from Django storage bytes."""
    if not uploaded:
        return None
    data = _uploaded_bytes(uploaded)
    if not data:
        return None
    try:
        from PIL import Image as PILImage
        with PILImage.open(BytesIO(data)) as im:
            im = im.copy()
            iw, ih = im.size
        if not iw or not ih:
            return None
        scale = min(float(max_width) / iw, float(max_height) / ih)
        flow = Image(BytesIO(data), width=iw * scale, height=ih * scale)
        flow.hAlign = "CENTER"
        return flow
    except Exception:
        return None


def _file_card(styles, title, uploaded, max_width=62 * mm, max_height=36 * mm):
    inner = Table(
        [
            [Paragraph(_escape(title).upper(), styles["label"])],
            [_file_flowable(styles, uploaded, max_width=max_width, max_height=max_height)],
        ],
        colWidths=[None],
    )
    inner.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return inner


def _file_grid(styles, items, columns=3, width=CONTENT_COL, max_height=36 * mm):
    if not items:
        return Spacer(1, 1)
    col_width = width / columns
    cells = [_file_card(styles, title, uploaded, max_width=max(18 * mm, col_width - 10 * mm), max_height=max_height) for title, uploaded in items]
    while len(cells) % columns:
        cells.append(_empty())
    rows = [cells[index:index + columns] for index in range(0, len(cells), columns)]
    table = Table(rows, colWidths=[col_width] * columns)
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def _first_file(files, *names):
    for name in names:
        uploaded = files.get(name)
        if uploaded:
            return uploaded
    return None


def _yes_no(first, second):
    return _text(first or second)


def _pdf_readers():
    try:
        from pypdf import PdfReader, PdfWriter
        return PdfReader, PdfWriter
    except ImportError:
        try:
            from PyPDF2 import PdfReader, PdfWriter
            return PdfReader, PdfWriter
        except ImportError:
            return None, None


def _is_inline_only_upload(uploaded):
    """Keep signature and passport-size photos in their designated form fields."""
    field = str(getattr(uploaded, "field_name", "") or "").casefold()
    name = _uploaded_name(uploaded).casefold()
    return any(token in field or token in name for token in (
        "signature", "signatory", "passport_photo", "passport photo", "passport size"
    ))


def _image_upload_as_pdf(path):
    """Render one uploaded image onto one full A4 page without cropping."""
    from PIL import Image as PILImage, ImageOps
    output = BytesIO()
    page_w, page_h = A4
    margin = 12 * mm
    with PILImage.open(path) as original:
        image = ImageOps.exif_transpose(original).convert("RGB")
        iw, ih = image.size
        if not iw or not ih:
            return b""
        scale = min((page_w - 2 * margin) / iw, (page_h - 2 * margin) / ih)
        dw, dh = iw * scale, ih * scale
        x, y = (page_w - dw) / 2, (page_h - dh) / 2
        pdf = pdf_canvas.Canvas(output, pagesize=A4)
        pdf.drawImage(ImageReader(image), x, y, width=dw, height=dh,
                      preserveAspectRatio=True, mask="auto")
        pdf.showPage()
        pdf.save()
    return output.getvalue()


def _convert_office_upload(path, output_dir):
    office = shutil.which("libreoffice") or shutil.which("soffice")
    if not office:
        return b""
    try:
        result = subprocess.run(
            [office, "--headless", "--convert-to", "pdf", "--outdir", output_dir, path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90, check=False,
        )
        converted = Path(output_dir) / (Path(path).stem + ".pdf")
        if result.returncode == 0 and converted.exists():
            return converted.read_bytes()
    except Exception:
        pass
    return b""


def _raddish_attachment_header_overlay(page_number=None):
    """Create the fixed Raddish header used on appended supporting-document pages."""
    output = BytesIO()
    pdf = pdf_canvas.Canvas(output, pagesize=A4)
    pdf.saveState()
    pdf.setFillColor(colors.white)
    pdf.rect(0, A4[1] - 14 * mm, A4[0], 14 * mm, stroke=0, fill=1)
    pdf.setFillColor(INK)
    pdf.setFont("Helvetica-Bold", 8.2)
    pdf.drawString(15 * mm, A4[1] - 7 * mm, "RADDISH TECHNOLOGY SDN BHD (1090126-D)")
    pdf.setFont("Helvetica-Bold", 8.0)
    raddish_right = 15 * mm + 153 * mm
    pdf.drawRightString(raddish_right, A4[1] - 7 * mm, "PRIVATE & CONFIDENTIAL")
    pdf.setStrokeColor(LINE)
    pdf.setLineWidth(0.35)
    pdf.line(15 * mm, A4[1] - 10 * mm, raddish_right, A4[1] - 10 * mm)
    pdf.restoreState()
    pdf.save()
    return output.getvalue()


def _image_upload_bytes_as_pdf(data):
    """Render image bytes onto one full A4 page without requiring a local path."""
    from PIL import Image as PILImage, ImageOps
    output = BytesIO()
    page_w, page_h = A4
    margin = 12 * mm
    with PILImage.open(BytesIO(data)) as original:
        image = ImageOps.exif_transpose(original).convert("RGB")
        iw, ih = image.size
        if not iw or not ih:
            return b""
        scale = min((page_w - 2 * margin) / iw, (page_h - 2 * margin) / ih)
        dw, dh = iw * scale, ih * scale
        x, y = (page_w - dw) / 2, (page_h - dh) / 2
        pdf = pdf_canvas.Canvas(output, pagesize=A4)
        pdf.drawImage(ImageReader(image), x, y, width=dw, height=dh,
                      preserveAspectRatio=True, mask="auto")
        pdf.showPage()
        pdf.save()
    return output.getvalue()


def _convert_office_upload_bytes(data, filename, output_dir):
    office = shutil.which("libreoffice") or shutil.which("soffice")
    if not office:
        return b""
    source = Path(output_dir) / (Path(filename).name or "attachment.docx")
    try:
        source.write_bytes(data)
        result = subprocess.run(
            [office, "--headless", "--convert-to", "pdf", "--outdir", output_dir, str(source)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90, check=False,
        )
        converted = Path(output_dir) / (source.stem + ".pdf")
        if result.returncode == 0 and converted.exists():
            return converted.read_bytes()
    except Exception:
        pass
    return b""


def _append_uploaded_pdfs(form_pdf_bytes, uploaded_files, page_header=None, passport_photo=None):
    """Append supporting uploads after the form; Nevigate reads through Django storage."""
    PdfReader, PdfWriter = _pdf_readers()
    if not PdfReader or not PdfWriter:
        return form_pdf_bytes
    writer = PdfWriter()
    temp_root = tempfile.mkdtemp(prefix="candidate_uploads_")
    try:
        form_pages = list(PdfReader(BytesIO(form_pdf_bytes)).pages)
        if page_header == "nevigate":
            # Remove the empty trailing page produced by the current Nevigate layout.
            while len(form_pages) > 1 and not (form_pages[-1].extract_text() or "").strip():
                form_pages.pop()
        for page in form_pages:
            writer.add_page(page)

        for index, uploaded in enumerate(uploaded_files or []):
            # Nevigate excludes only the passport photo (already placed in its box).
            # All remaining uploaded files are appended as separate attachments.
            if page_header == "nevigate" and (
                _is_nevigate_passport_photo(uploaded)
                or (
                    passport_photo is not None
                    and getattr(uploaded, "pk", None) == getattr(passport_photo, "pk", None)
                )
            ):
                continue
            if page_header not in {"nevigate", "raddish"} and _is_inline_only_upload(uploaded):
                continue
            if page_header == "raddish" and _is_raddish_inline_passport_photo(uploaded):
                continue

            filename = _uploaded_name(uploaded)
            ext = Path(filename).suffix.casefold()
            if page_header == "nevigate":
                data = _uploaded_bytes(uploaded)
                if not data:
                    continue
                if ext == ".pdf":
                    attachment = data
                elif ext in IMAGE_EXTS:
                    try:
                        attachment = _image_upload_bytes_as_pdf(data)
                    except Exception:
                        attachment = b""
                elif ext in {".doc", ".docx", ".odt", ".rtf", ".txt"}:
                    item_dir = tempfile.mkdtemp(prefix=f"upload_{index}_", dir=temp_root)
                    attachment = _convert_office_upload_bytes(data, filename, item_dir)
                else:
                    attachment = b""
            else:
                path = _uploaded_path(uploaded)
                if not path:
                    continue
                attachment = b""
                try:
                    if ext == ".pdf":
                        attachment = Path(path).read_bytes()
                    elif ext in IMAGE_EXTS:
                        attachment = _image_upload_as_pdf(path)
                    elif ext in {".doc", ".docx", ".odt", ".rtf", ".txt"}:
                        item_dir = tempfile.mkdtemp(prefix=f"upload_{index}_", dir=temp_root)
                        attachment = _convert_office_upload(path, item_dir)
                except Exception:
                    attachment = b""

            if not attachment:
                continue
            try:
                for page in PdfReader(BytesIO(attachment)).pages:
                    if page_header == "raddish":
                        try:
                            overlay = PdfReader(BytesIO(_raddish_attachment_header_overlay())).pages[0]
                            page.merge_page(overlay)
                        except Exception:
                            pass
                    writer.add_page(page)
            except Exception:
                continue

        output = BytesIO()
        writer.write(output)
        return output.getvalue()
    except Exception:
        return form_pdf_bytes
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


def _is_raddish_inline_passport_photo(uploaded):
    field = re.sub(r"[^a-z0-9]", "", str(getattr(uploaded, "field_name", "") or "").casefold())
    filename = re.sub(r"[^a-z0-9]", "", _uploaded_name(uploaded).casefold())
    return any(token in field or token in filename for token in (
        "passportphoto", "passportsizephoto", "raddishpassportphoto", "candidatephoto"
    ))


def _on_page(canvas, doc):
    """Draw a neutral page footer without Stalwart branding."""
    canvas.saveState()
    canvas.setStrokeColor(LINE)
    canvas.setLineWidth(0.4)
    canvas.line(15 * mm, 10 * mm, A4[0] - 15 * mm, 10 * mm)
    canvas.setFillColor(MUTED)
    canvas.setFont("Helvetica", 8)
    canvas.drawRightString(A4[0] - 15 * mm, 6.5 * mm, f"Page {doc.page}")
    canvas.restoreState()


def _brand_header(styles, company, form_slug, position_applied="", tecforte_photo=None):
    """Render the correct company logo/name and a clean application title."""
    slug = (form_slug or "").lower()
    company_lower = (company or "").lower()
    is_tecforte = slug == "tecforte" or "tecforte" in company_lower

    if is_tecforte:
        logo_name = "company-tecforte.png"
        # Match the original TecForte form: logo on the left, company
        # registration/address in the centre, and the applicant photo box
        # on the right.  This branch is used only for TecForte PDFs.
        logo_width, logo_height = 48 * mm, 21 * mm
        company_style = ParagraphStyle(
            "TecforteCompanyName", parent=styles["subtitle"],
            fontName="Helvetica-Bold", fontSize=8.2, leading=10,
            textColor=INK, alignment=TA_LEFT,
        )
        address_style = ParagraphStyle(
            "TecforteAddress", fontName="Helvetica", fontSize=7.1,
            leading=8.5, textColor=INK, alignment=TA_LEFT,
        )
        address_block = Table([
            [Paragraph("Tecforte Sdn Bhd (680593-P)", company_style)],
            [Paragraph(
                "B-8-3 Block B West, PJ8 Office,<br/>"
                "No. 23 Jalan Barat, Seksyen 8,<br/>"
                "46050 Petaling Jaya, Selangor, Malaysia<br/>"
                "Tel: 603 - 7960 5009  Fax: 603 - 7960 5010<br/>"
                "E-mail: info@tecforte.com<br/>"
                "Web site: www.tecforte.com",
                address_style
            )],
        ], colWidths=[91 * mm], hAlign="LEFT")
        address_block.setStyle(TableStyle([
            # Keep the address at its original left-side position in the middle header column.
            ("ALIGN", (0, 0), (-1, -1), "LEFT"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        logo = _static_image(logo_name, logo_width, logo_height)
        photo_content = None
        if tecforte_photo:
            try:
                photo_content = _file_flowable(
                    styles, tecforte_photo, max_width=23 * mm, max_height=28 * mm
                )
            except Exception:
                photo_content = None
        if photo_content is None:
            photo_content = Paragraph("Photo", ParagraphStyle(
                "TecfortePhotoLabel", parent=styles["muted"],
                fontSize=7.5, leading=9, alignment=1, textColor=INK
            ))
        photo_box = Table(
            [[photo_content]],
            colWidths=[25 * mm], rowHeights=[30 * mm],
        )
        photo_box.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor("#555555")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 1),
            ("RIGHTPADDING", (0, 0), (-1, -1), 1),
            ("TOPPADDING", (0, 0), (-1, -1), 1),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ]))
        header_row = Table(
            [[logo or Paragraph("TEC FORTE", styles["brand"]), address_block, photo_box]],
            colWidths=[52 * mm, 103 * mm, 25 * mm],
        )
    else:
        is_insite = slug == "insitemy" or "insite" in company_lower
        if is_insite:
            logo_name = "company-insitemy.png"
            # Three equal-sized header slots: left logo, centre title, right logo.
            # All three share the same row height and equal column width so their
            # visual centres align exactly as in the supplied original form.
            display_name = "InsiteMY Sdn Bhd"
            # Keep both logos and JOB APPLICATION FORM on ONE physical line,
            # matching the supplied Excel header (left / centre / right).
            # The wider centre column prevents the title wrapping onto two lines.
            header_height = 18 * mm
            insite_logo_width, insite_logo_height = 48 * mm, 12 * mm
            orangefin_logo_width, orangefin_logo_height = 48 * mm, 16 * mm
            logo = _static_image(logo_name, insite_logo_width, insite_logo_height)
            orangefin_logo = _orangefin_logo_flowable(
                max_width=orangefin_logo_width,
                max_height=orangefin_logo_height,
            )
            if logo:
                logo.hAlign = "CENTER"
            if orangefin_logo:
                orangefin_logo.hAlign = "CENTER"
            name_style = ParagraphStyle(
                "InsiteMYJobApplicationTitle", parent=styles["subtitle"],
                fontName="Helvetica-Bold", fontSize=16, leading=18,
                alignment=TA_CENTER, textColor=INK,
                spaceBefore=0, spaceAfter=0,
            )
            header_row = Table(
                [[logo or Paragraph(display_name, styles["brand"]),
                  Paragraph("JOB APPLICATION FORM", name_style),
                  orangefin_logo or Paragraph("", styles["muted"])]],
                colWidths=[50 * mm, 80 * mm, 50 * mm],
                rowHeights=[header_height],
            )
        else:
            logo_name = "company-macrokiosk.png"
            logo_width, logo_height = 55 * mm, 15 * mm
            display_name = "MacroKiosk Sdn Bhd"
            logo = _static_image(logo_name, logo_width, logo_height)
            name_style = ParagraphStyle(
                "CompanyName", parent=styles["subtitle"],
                fontName="Helvetica-Bold", fontSize=12, leading=15,
                alignment=TA_LEFT, textColor=INK,
            )
            # MacroKiosk PDF: keep its existing logo/header unchanged.
            header_row = Table(
                [[logo or Paragraph(display_name, styles["brand"]), Paragraph("", name_style)]],
                colWidths=[65 * mm, 105 * mm],
            )

    header_row.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    title_style = ParagraphStyle(
        "EmploymentApplicationTitle", fontName="Helvetica-Bold",
        fontSize=13, leading=16, alignment=1, textColor=INK,
        spaceBefore=5, spaceAfter=9,
    )
    is_insite = not is_tecforte and (slug == "insitemy" or "insite" in company_lower)
    is_macro = not is_tecforte and not is_insite
    title_text = (
        "JOB APPLICATION FORM" if is_insite
        else ("APPLICATION FOR EMPLOYMENT" if is_macro else "EMPLOYMENT APPLICATION FORM")
    )
    title = Paragraph(title_text, title_style)
    elements = []
    if is_macro:
        confidential_style = ParagraphStyle(
            "MacroKioskConfidential", fontName="Helvetica-Bold",
            fontSize=8, leading=10, alignment=TA_RIGHT, textColor=MUTED,
        )
        confidential_row = Table(
            [[Paragraph("Private &amp; Confidential", confidential_style)]],
            colWidths=[PAGE_WIDTH],
        )
        confidential_row.setStyle(TableStyle([
            ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        elements.append(confidential_row)
    elements.append(header_row)
    if is_insite:
        reference_style = ParagraphStyle(
            "InsiteMYFormReference", parent=styles["muted"],
            fontSize=7, leading=9, alignment=TA_RIGHT, textColor=MUTED,
            spaceBefore=0, spaceAfter=3,
        )
        rule = Table([[""]], colWidths=[PAGE_WIDTH])
        rule.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, -1), 0.8, INK),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ]))
        elements.append(rule)
        elements.append(Paragraph(
            "InsiteMY.com/HR/Interview/JobApplicationForm/2023.06.27",
            reference_style,
        ))
    if not is_insite:
        elements.append(title)

    if not is_tecforte and not is_macro and (str(position_applied or "").strip() or is_macro):
        position_style = ParagraphStyle(
            "PositionAppliedValue", parent=styles["value"],
            fontSize=9, leading=12, textColor=INK,
        )
        if str(position_applied or "").strip():
            position_label_text = (
                "POST APPLIED FOR" if is_macro
                else ("POSITION APPLIED" if is_insite else "POSITION APPLIED FOR")
            )
            position_label = Paragraph(
                f'<font name="Helvetica-Bold" color="#0b7a75">{position_label_text}</font>',
                styles["label"],
            )
            position_value = Paragraph(_escape(position_applied), position_style)
            position_box = Table([[position_label, position_value]], colWidths=[PAGE_WIDTH / 2, PAGE_WIDTH / 2])
            position_box.setStyle(TableStyle([
                ("BOX", (0, 0), (-1, -1), 0.6, LINE),
                ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
            ]))
            elements.append(position_box)
        if is_macro:
            company_box = Table(
                [[Paragraph('<font name="Helvetica-Bold" color="#0b7a75">COMPANY</font>', styles["label"]),
                  Paragraph("MacroKiosk Sdn Bhd", position_style)]],
                colWidths=[PAGE_WIDTH / 2, PAGE_WIDTH / 2],
            )
            company_box.setStyle(TableStyle([
                ("BOX", (0, 0), (-1, -1), 0.6, LINE),
                ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
            ]))
            elements.append(company_box)
    elements.append(Spacer(1, 4))
    return KeepTogether(elements)


def _build_insite(styles, app, ctx):
    pi = ctx.get("pi") or {}
    iq = ctx.get("iq") or {}
    consent = ctx.get("consent") or {}
    emp = ctx.get("emp") or {}
    ref = ctx.get("ref") or {}
    decl = ctx.get("decl") or {}
    files = ctx.get("files_by_field") or {}

    def _insite_height_in_meters(value):
        """Display the stored InsiteMY height in the original form's meter unit."""
        raw = str(value or "").strip()
        if not raw:
            return "—"
        match = re.search(r"[-+]?\d+(?:\.\d+)?", raw.replace(",", ""))
        if not match:
            return raw
        number = float(match.group(0))
        # Values above 3 are centimetres; smaller values are already metres.
        meters = number / 100.0 if number > 3 else number
        return f"{meters:g} METER"

    story = []
    story.extend(_section(styles, "Personal Details", _field_grid(styles, [
        ("Name", pi.get("name") or (app.candidate.full_name if app.candidate else "")),
        ("NRIC/Passport No", pi.get("passportnumber")),
        ("Nationality", pi.get("nationality")),
        ("Date of Birth", pi.get("dob")),
        ("Age", pi.get("age")),
        ("Gender", pi.get("gender")),
        ("Race", pi.get("race")),
        ("Marital Status", pi.get("marital_status")),
    ], 3), logo="personal-details.png"))
    story.extend(_section(
        styles,
        "Address Information",
        _banner(styles, "Residential Address"),
        _field_grid(styles, [
            ("Address", pi.get("residential_address")),
            ("City", pi.get("residential_city")),
            ("State", pi.get("residential_state")),
            ("Country", pi.get("residential_country")),
            ("Postcode", pi.get("residential_pincode")),
        ], 3),
        _banner(styles, "Permanent Address"),
        _field_grid(styles, [
            ("Address", pi.get("permanent_address")),
            ("City", pi.get("permanent_city")),
            ("State", pi.get("permanent_state")),
            ("Country", pi.get("permanent_country")),
            ("Postcode", pi.get("permanent_pincode")),
        ], 3),
        logo="address.png",
    ))
    story.extend(_section(styles, "Personal Health Metrics", _field_grid(styles, [
        ("Height (METER)", _insite_height_in_meters(pi.get("height"))),
        ("Weight (KG)", f"{pi.get('weight')} KG" if pi.get("weight") else "—"),
        ("BMI (Body Mass Index)", pi.get("bmi")),
    ]), logo="personal-health-metrics.png"))
    story.extend(_section(styles, "Contact Information", _field_grid(styles, [
        ("Email Address", pi.get("email") or (app.candidate.email if app.candidate else "")),
        ("Mobile Phone", pi.get("phone") or (app.candidate.phone if app.candidate else "")),
    ], 2), logo="contact-information.png"))
    story.extend(_section(styles, "Others", _field_grid(styles, [
        ("Do you have any special medical condition?", pi.get("medical_display")),
        ("Have you been convicted of a criminal offence (felony or mis-demeanour)?", pi.get("criminal_display")),
    ], 2), logo="others.png"))
    story.extend(_section(
        styles,
        "IQ Test",
        Paragraph(
            "Participation in the IQ test is part of our evaluation process to assess cognitive abilities and problem-solving skills relevant to the position.",
            styles["muted"],
        ),
    ))
    story.extend(_section(styles, "Part A: IQ Test",
        _qa(styles, "<b>1.</b> At a conference, 12 members shook hands with each other before &amp; after the meeting. How many total numbers of handshakes occurred?", iq.get("iq_q1")),
        _qa(styles, "<b>2 (a).</b> A fisherman has 5 fishes (namely A, B, C, D, E) each having a different weight.", iq.get("iq_q2")),
        _qa(styles, "<b>2 (b).</b> Which of the following is the lightest?", iq.get("iq_q3")),
        _qa(styles, "<b>3.</b> Which number should come next in the series 1, 3, 6, 10, 15, ......", iq.get("iq_q4")),
        _qa(styles, "<b>4.</b> If 10 people can do a piece of work in 5 days, working 2 hours a day; how long will 2 people take to do the same work, working 5 hours a day?", iq.get("iq_q5")),
        _qa(styles, "<b>5.</b> 87 kg of potatoes are distributed in two boxes. One box weighs 11 kg less than the other one. How many kilograms of potatoes does the lighter box contain?", iq.get("iq_response_1")),
        logo="iq-test-1.png",
    ))
    story.extend(_section(styles, "Part B: Programming Test",
        _qa(styles, '<b>1.</b> Please write a simple module using "do while…. Loop" to display the following result:', iq.get("iq_response_2")),
        logo="iq-test-2.png",
    ))
    story.extend(_section(styles, "Part C: SQL Test",
        _qa(styles, '<b>1.</b> Please write the SQL statement to display record with "Title" as "Pn".', iq.get("iq_response_3")),
        _qa(styles, '<b>2.</b> Please write the SQL statement to display "Customer" name start with "H".', iq.get("iq_response_4")),
        _qa(styles, '<b>3.</b> Please write the SQL statement to find the sum of all "OrderPrice" fields group individual customer.', iq.get("iq_response_5")),
        _qa(styles, '<b>4.</b> Please write the SQL statement to display the records for "OrderDate" is belong to year 2009 only.', iq.get("iq_response_6")),
        _qa(styles, '<b>5.</b> Please write the SQL statement to display "Customer" name only and this query must avoid retrieving duplicate "Customer" name.', iq.get("iq_response_7")),
        logo="iq-test-3.png",
    ))
    story.extend(_section(styles, "Consent Form",
        Paragraph(
            f'I <b>{_escape(consent.get("consentname") or (app.candidate.full_name if app.candidate else ""))}</b> hereby authorize Insite MY Systems Sdn Bhd (the "Company") of Unit 17-11, Level 17, Tower A, Vertical Business Suite, Avenue 3 Bangsar South, No 8 Jalan Kerinchi, 59200 Kuala Lumpur. A telephone facsimile (fax) or scan copies of this consent shall be considered as valid as the original consent.',
            styles["body"],
        ),
        Paragraph("I hereby consent to the Company's verification of all the information I have provided on my application form, medical histories, background records, and CTOS checks on a continuing basis.", styles["body"]),
        _field_grid(styles, [
            ("Applicant Name", consent.get("appname") or (app.candidate.full_name if app.candidate else "")),
            ("Applicant NRIC", consent.get("nric") or pi.get("passportnumber")),
            ("Dated", consent.get("date")),
        ]),
        logo="consent-form.png",
        top_logo="insitemy-consent-logo.png",
    ))
    # The original InsiteMY checklist contains nine document items. The
    # current candidate page stores the supporting uploads as ApplicationFile
    # records, while the application, IQ test and consent are stored as data.
    # Show the complete original checklist and derive each status from those
    # existing records without changing the submission/database structure.
    iq_required_fields = [
        *(f"iq_q{number}" for number in range(1, 6)),
        *(f"iq_response_{number}" for number in range(1, 8)),
    ]
    iq_completed = all(str(iq.get(key) or "").strip() for key in iq_required_fields)
    consent_completed = all(
        str(consent.get(key) or "").strip()
        for key in ("consentname", "appname", "nric", "date")
    )
    payslip_file = files.get("payslips") or files.get("payslip") or files.get("payslip_1")
    known_document_keys = {
        "personality_test_result", "updated_resume", "identity_document",
        "academic_certificate", "academic_certificate_2", "academic_certificate_3",
        "payslips", "payslips_2", "payslips_3", "payslip", "payslip_1",
        "payslip_2", "payslip_3", "applicant_signature",
    }
    other_uploads = [
        (getattr(uploaded, "field_name", "") or _pretty_field(key), uploaded)
        for key, uploaded in files.items()
        if key not in known_document_keys and not str(key).startswith("consent_attachment_")
    ]
    checklist = [
        ("Completed Job Application Form", "Submitted"),
        ("Completed DISC Personality Test", "Attached" if files.get("personality_test_result") else "Not attached"),
        ("Copy of Academic Certificate", "Attached" if files.get("academic_certificate") else "Not attached"),
        ("Completed Consent Form", "Completed" if consent_completed else "Not completed"),
        ("Updated Resume", "Attached" if files.get("updated_resume") else "Not attached"),
        ("Copy of latest 3 months payslip", "Attached" if payslip_file else "Not attached"),
        ("Completed IQ / IT Test", "Completed" if iq_completed else "Not completed"),
        ("Copy of MyKad/NRIC/Passport", "Attached" if files.get("identity_document") else "Not attached"),
        ("Others", ", ".join(_pretty_field(getattr(uploaded, "field_name", "") or key) for key, uploaded in other_uploads) or "Not attached"),
    ]
    story.extend(_section(
        styles,
        "Documents Submitted",
        _field_grid(styles, checklist, 2),
        _file_grid(styles, [
            ("Personality Test Result", files.get("personality_test_result")),
            ("Updated Resume", files.get("updated_resume")),
            ("MyKad/NRIC/Passport", files.get("identity_document")),
            ("Academic Certificate", files.get("academic_certificate")),
            ("Academic Certificate 2", files.get("academic_certificate_2")),
            ("Academic Certificate 3", files.get("academic_certificate_3")),
        ], 3, width=CONTENT_COL),
        _banner(styles, "Last 3 Months Payslip", width=CONTENT_COL),
        _file_grid(styles, [
            ("Pay Slip 1", payslip_file),
            ("Pay Slip 2", files.get("payslip_2") or files.get("payslips_2")),
            ("Pay Slip 3", files.get("payslip_3") or files.get("payslips_3")),
        ], 3, width=CONTENT_COL),
        *([_banner(styles, "Other Supporting Documents", width=CONTENT_COL),
           _file_grid(styles, [(label, uploaded) for label, uploaded in other_uploads], 3, width=CONTENT_COL)] if other_uploads else []),
    ))
    story.extend(_section(styles, "Employment Expectations", _field_grid(styles, [
        ("Willing to Travel", emp.get("willing_to_travel")),
        ("Willing to Relocates", emp.get("willing_to_relocates")),
        ("Possess Own Transport", emp.get("own_transport")),
        ("Last Drawn Salary (RM)", emp.get("lastsalary")),
        ("Expected Salary (RM)", emp.get("expectedsalary")),
        ("Notice Period / Availability", emp.get("notice_period")),
        ("If you are refer by an Insitemy Staff, please state his/her name", emp.get("stalwart_referral")),
    ]), logo="employment-expectations.png"))
    story.extend(_section(
        styles,
        "References Details",
        _banner(styles, "Reference 1"),
        _field_grid(styles, [
            ("Name", ref.get("ref1name")),
            ("Position", ref.get("ref1pos")),
            ("Company", ref.get("ref1com")),
            ("Email Address", ref.get("ref1email")),
            ("Mobile Number", ref.get("ref1phn")),
        ]),
        _banner(styles, "Reference 2"),
        _field_grid(styles, [
            ("Name", ref.get("ref2name")),
            ("Position", ref.get("ref2pos")),
            ("Company", ref.get("ref2com")),
            ("Email Address", ref.get("ref2email")),
            ("Mobile Number", ref.get("ref2phn")),
        ]),
        logo="reference-details.png",
    ))
    signature_upload = _first_file(
        files, "applicant_signature", "signature_of_applicant", "declaration_signature"
    )
    if not signature_upload:
        signature_upload = next((
            uploaded for key, uploaded in files.items()
            if "signature" in str(key).casefold() and uploaded
            and "pdpa" not in str(key).casefold()
        ), None)
    signature_heading = Paragraph(
        '<font name="Helvetica-Bold" size="7.5" color="#0b7a75">APPLICANT\'S SIGNATORY</font>',
        styles["value"],
    )
    signature_image = (
        _file_flowable(styles, signature_upload, max_width=55 * mm, max_height=22 * mm)
        if signature_upload else Paragraph("No file uploaded", styles["muted"])
    )
    signature_row = Table(
        [[signature_heading, signature_image]],
        colWidths=[CONTENT_COL * .35, CONTENT_COL * .65],
    )
    signature_row.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.extend(_section(styles, "Applicant Declaration",
        Paragraph("I certify that information contained in this application is true and complete. I understand that false information may be grounds for not hiring me or for immediate termination of the employment at any point in the future if I am hired. I authorize the verification of any or all information listed above.", styles["body"]),
        _field_grid(styles, [
            ("Date Applied", decl.get("dateapplied")),
        ], width=CONTENT_COL),
        signature_row,
    ))
    return story


def _build_tecforte(styles, app, ctx):
    """Render Tecforte's application using the original form's exact sections and table headings."""
    data = app.data if isinstance(app.data, dict) else {}
    fields = data.get("tecforte_application")
    if not isinstance(fields, dict):
        fields = data
    files = ctx.get("files_by_field") or {}

    # Tecforte's original form is information-dense. Keep its content/order
    # unchanged, but use a tighter section shell so unused lower-page space
    # is used by the following sections.
    def tsection(title, *flowables, **kwargs):
        kwargs["compact"] = True
        return _section(styles, title, *flowables, **kwargs)

    labels = {
        "position_applied_for": "Position Applied For", "date": "Date",
        "employee_referral_employee_name_and_work_location": "Employee Referral (please provide name of employee and his/her work location)",
        "direct_job_portal_newspaper_e_mail_hr_recruiter": "Direct (please circle the appropriate one): Online job portal (JobStreet, Monster etc); newspaper, e-mail; HR / recruiter",
        "third_party_agency_name": "Third Party Agency (please provide name of the 3rd party agency)",
        "others_please_specify": "Others (please specify)",
        "full_name": "Full Name", "birthdate": "Birthdate", "birthplace_city_state": "Birthplace (City, State)",
        "age": "Age", "i_c_no_new": "I/C No (New)", "i_c_no_old": "I/C No (Old)",
        "race": "Race", "marital_status": "Marital Status", "name_of_spouse": "Name of Spouse",
        "no_of_children": "No of Children", "epf_no": "EPF No", "socso_no": "SOCSO No", "income_tax_no": "Income Tax No",
        "address": "Address", "permanent_tel_home": "Tel: Home", "tel_office": "Tel: Office",
        "tel_mobile": "Tel: Mobile", "permanent_fax_number": "Fax Number", "e_mail": "E-Mail",
        "home_address": "Home Address", "tel_home": "Tel: Home", "fax_number": "Fax Number",
        "expected_salary": "Expected Salary", "date_of_commencement": "Date of Commencement",
        "notice_of_termination": "Notice of Termination", "signature_of_applicant": "Signature of Applicant",
        "declaration_date": "Date",
    }

    def val(key):
        value = fields.get(key)
        if isinstance(value, (list, tuple, set)):
            value = ", ".join(str(x) for x in value if str(x).strip())
        return value

    def _normal_key(value):
        return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())

    def _indexed_values(prefixes):
        """Return indexed values in numeric order, preserving their own field indices."""
        if isinstance(prefixes, str):
            prefixes = [prefixes]
        found = {}
        for key, value in fields.items():
            key_text = str(key)
            for prefix in prefixes:
                if key_text.startswith(prefix):
                    match = re.search(r"(\d+)$", key_text)
                    if match:
                        found[int(match.group(1))] = value
                    break
        return [(index, value) for index, value in sorted(found.items())]

    def _indexed_row_map(prefixes):
        """Build an index->value map for one column without borrowing other columns' rows."""
        return dict(_indexed_values(prefixes))

    def _nonempty(value):
        if isinstance(value, (list, tuple, set)):
            return any(str(item).strip() for item in value)
        return value is not None and str(value).strip() != ""

    def health_value(key, detail=False):
        """Read only the exact TecForte health field (or its explicit legacy alias).

        Do not fuzzy-match by words such as "health", "medical" or "date":
        those matches can pull unrelated dates into Answer/Details columns.
        """
        aliases = {
            "health_job_denied": (
                "work_related_health_history", "work_related_health",
                "health_work_related", "work_health_history", "work_related_history",
                "work_related_health_history_answer", "work_related_health_history_yes_no",
                "job_denied_on_health", "job_denied_on_health_answer",
                "have_you_ever_left_or_been_denied_a_job_on_health_grounds",
                "have_you_ever_left_or_been_denied_a_job_on_health_grounds_answer",
                "left_or_denied_job_on_health_grounds",
            ),
            "health_job_denied_details": (
                "work_related_health_history_details", "work_related_health_details",
                "health_work_related_details", "job_denied_on_health_details",
            ),
        }
        candidates = [key, *aliases.get(key, ())]
        normalized = {_normal_key(candidate) for candidate in candidates}

        def find_exact(node):
            if isinstance(node, dict):
                for child_key, child_value in node.items():
                    if _normal_key(child_key) in normalized and _nonempty(child_value):
                        if isinstance(child_value, dict):
                            for value_key in ("answer", "yes_no", "yesno", "response", "value", "selected"):
                                nested = child_value.get(value_key)
                                if _nonempty(nested):
                                    return nested
                        elif isinstance(child_value, (list, tuple, set)):
                            return ", ".join(str(item) for item in child_value if _nonempty(item))
                        else:
                            return child_value
                for child_value in node.values():
                    found = find_exact(child_value)
                    if _nonempty(found):
                        return found
            elif isinstance(node, (list, tuple)):
                for child_value in node:
                    found = find_exact(child_value)
                    if _nonempty(found):
                        return found
            return ""

        return find_exact(data)

    def ptxt(value, fallback=""):
        # The original Tecforte form leaves unanswered cells empty; do not print dash placeholders.
        raw = value if value is not None else fallback
        raw = str(raw).strip()
        safe = xml_escape(raw).replace("\n", "<br/>") if raw else ""
        return Paragraph(safe, styles["value"])

    def field_pairs(keys, keep_blank=False):
        pairs=[]
        for key in keys:
            value=val(key)
            if keep_blank or (value is not None and str(value).strip()):
                pairs.append((labels.get(key, key.replace("_", " ").title()), value if value is not None and str(value).strip() else ""))
        return pairs

    def table(headers, rows, widths=None, font_size=8, spans=None, repeat_rows=1, title=None):
        head_style=ParagraphStyle("TecforteOriginalTableHead", parent=styles["table_head"],
                                  textColor=INK, fontName="Helvetica-Bold", fontSize=font_size, leading=10)
        data_rows=[]
        if title:
            title_style = ParagraphStyle("TecforteTableTitle", parent=styles["section"], fontSize=9.5, leading=12)
            data_rows.append([Paragraph(_escape(title), title_style)] + [Paragraph("", head_style) for _ in headers[1:]])
        if headers and any(str(h).strip() for h in headers):
            data_rows.append([Paragraph(_escape(h) if str(h).strip() else "", head_style) for h in headers])
        for row in rows:
            data_rows.append([ptxt(v) for v in row])
        if len(data_rows)==1:
            data_rows.append([ptxt("") for _ in headers])
        if widths is None:
            widths=[CONTENT_COL/len(headers)]*len(headers)
        t=Table(data_rows, colWidths=widths, repeatRows=repeat_rows, hAlign="LEFT", splitByRow=1)
        table_commands = [
            ("BACKGROUND",(0,0),(-1,0),HEADER_BG),
            ("VALIGN",(0,0),(-1,-1),"TOP"),
            ("LEFTPADDING",(0,0),(-1,-1),4), ("RIGHTPADDING",(0,0),(-1,-1),4),
            ("TOPPADDING",(0,0),(-1,-1),2.5), ("BOTTOMPADDING",(0,0),(-1,-1),2.5),
        ]
        if title:
            table_commands.append(("SPAN", (0, 0), (len(headers)-1, 0)))
            table_commands.append(("BACKGROUND", (0, 0), (-1, 0), HEADER_BG))
            table_commands.append(("LEFTPADDING", (0, 0), (-1, 0), 6))
            table_commands.append(("TOPPADDING", (0, 0), (-1, 0), 6))
            table_commands.append(("BOTTOMPADDING", (0, 0), (-1, 0), 6))
        row_offset = 1 if title else 0
        for span in spans or []:
            table_commands.append(("SPAN", (span[0], span[1] + row_offset), (span[2], span[3] + row_offset)))
        # Apply the grid after spans, and draw a clean outer border so merged
        # section rows (including the health-history headings) don't get broken
        # vertical lines through their text.
        table_commands.extend([
            ("GRID", (0, 0), (-1, -1), 0.35, LINE),
            ("BOX", (0, 0), (-1, -1), 0.45, LINE),
        ])
        t.setStyle(TableStyle(table_commands))
        return t

    def indexed_rows(prefixes, row_indexes=None, require_first=False):
        # Keep columns aligned by their own numeric suffix.  By default the
        # first column controls row identity; unrelated extra suffixes in
        # another column must not create stray/misaligned rows.
        columns = [_indexed_row_map(prefix) for prefix in prefixes]
        if row_indexes is None:
            row_indexes = sorted(columns[0]) if columns else []
        result = []
        for index in row_indexes:
            row = [column.get(index, "") for column in columns]
            if require_first and (not row or not _nonempty(row[0])):
                continue
            if any(_nonempty(value) for value in row):
                result.append(row)
        return result

    story=[]
    # Keep current branded UI and icons; only section names, content and tables follow the source form.
    story.extend(tsection("Position Applied For",
        table(["Position Applied For", "Date"], [[val("position_applied_for") or "", val("date") or ""]], [CONTENT_COL*.62, CONTENT_COL*.38]),
        
        table(["How do you learn about this position?", "Details"], [
            ["1. Employee Referral (please provide name of employee and his/her work location)", val("employee_referral_employee_name_and_work_location") or ""],
            ["2. Direct (please circle the appropriate one): Online job portal (JobStreet, Monster etc); newspaper, e-mail; HR / recruiter", val("direct_job_portal_newspaper_e_mail_hr_recruiter") or ""],
            ["3. Third Party Agency (please provide name of the 3rd party agency)", val("third_party_agency_name") or ""],
            ["4. Others (please specify)", val("others_please_specify") or ""],
        ], [CONTENT_COL*.62, CONTENT_COL*.38]),
        Paragraph("Please attach a copy of your curriculum vitae, academic certificates and testimonials.", styles["meta"]),
        logo="position-applied.png"))

    story.extend(tsection("A. PERSONAL INFORMATION", table(
        ["Personal Information", "Details"], [
            [labels[k], val(k) or ""] for k in ["full_name","birthdate","birthplace_city_state","age","i_c_no_new","i_c_no_old","race","marital_status","name_of_spouse","no_of_children","epf_no","socso_no","income_tax_no"]
        ], [CONTENT_COL*.48, CONTENT_COL*.52]), logo="personal-details.png"))

    story.extend(tsection("B. CONTACT INFORMATION", table(
        ["Contact Information", "Details"], [[labels[k], val(k) or ""] for k in ["address","permanent_tel_home","tel_office","tel_mobile","permanent_fax_number","e_mail"]],
        [CONTENT_COL*.48, CONTENT_COL*.52]), logo="personal-details.png"))

    story.extend(tsection("C. PERMANENT ADDRESS", table(
        ["Permanent Address", "Details"], [[labels[k], val(k) or ""] for k in ["home_address","tel_home","fax_number"]],
        [CONTENT_COL*.48, CONTENT_COL*.52]), logo="personal-details.png"))

    school_names = _indexed_row_map("tec_name_of_school_")
    school_periods = {
        int(match.group(1)): value
        for key, value in fields.items()
        if str(key).startswith("tec_period_")
        and not str(key).startswith((
            "tec_period_of_institute___computer___software_",
            "tec_period_university_", "tec_university_period_", "tec_period_of_university_"
        ))
        and (match := re.search(r"(\d+)$", str(key)))
    }
    school_certificates = _indexed_row_map("tec_certificates_obtained_")
    uni_names = _indexed_row_map("tec_name_of_institute___computer___software_")
    uni_degrees = _indexed_row_map("tec_degree___diploma___certificate_")

    # Some TecForte form versions submit one continuous Period list for both
    # academic subsections.  The first set belongs to (a) Secondary; the
    # remaining values belong to (b) University.  Prefer a dedicated
    # university-period field whenever that version of the form provides one.
    uni_periods = _indexed_row_map([
        "tec_period_of_institute___computer___software_",
        "tec_university_period_",
        "tec_period_university_",
        "tec_period_of_university_",
    ])
    school_indexes = sorted(school_names)
    academic_school = [
        [school_names.get(i, ""), school_periods.get(i, ""), school_certificates.get(i, "")]
        for i in school_indexes
        if any(_nonempty(v) for v in (
            school_names.get(i, ""), school_periods.get(i, ""), school_certificates.get(i, "")
        ))
    ]
    uni_indexes = sorted(uni_names)
    if not any(_nonempty(v) for v in uni_periods.values()):
        # The legacy form used a single indexed period sequence for both
        # subsections (school rows first, university rows immediately after).
        ordered_periods = [value for _, value in sorted(school_periods.items())]
        uni_period_values = ordered_periods[len(school_indexes):len(school_indexes) + len(uni_indexes)]
        uni_periods = {index: uni_period_values[pos] for pos, index in enumerate(uni_indexes)
                       if pos < len(uni_period_values)}
    academic_uni = [
        [uni_names.get(i, ""), uni_periods.get(i, ""), uni_degrees.get(i, "")]
        for i in uni_indexes
        if any(_nonempty(v) for v in (
            uni_names.get(i, ""), uni_periods.get(i, ""), uni_degrees.get(i, "")
        ))
    ]
    story.extend(tsection("D. ACADEMIC QUALIFICATIONS",
        Paragraph("(please provide in chronological order)", styles["meta"]),
        Paragraph("(Candidates with information technology, computer and technical background please fill extra information in page 3)", styles["meta"]),
        _banner(styles,"a) Secondary/Vocational/Polytechnic"),
        table(["Name of School","Period","Certificates Obtained"],academic_school,[CONTENT_COL*.46,CONTENT_COL*.20,CONTENT_COL*.34]),
        Spacer(1,4), _banner(styles,"b) University/Professional/Technical Qualifications"),
        table(["Name of Institute/Computer/Software","Period","Degree/Diploma/Certificate"],academic_uni,[CONTENT_COL*.46,CONTENT_COL*.20,CONTENT_COL*.34]),
        logo="education.png"))

    # TecForte E. Skills/Language uses fixed rows and a single proficiency
    # selection per row. Read the new radio field first; legacy Good/Fair/Medium
    # inputs remain supported for older submitted applications.
    def skill_rating(index, column):
        selected = str(val(f"tec_language_rating_{index}") or "").strip().lower()
        if selected in {"good", "fair", "medium"}:
            return selected.title() if selected == column else ""
        # Older versions used free-text cells. Only accept an exact proficiency
        # word from those legacy cells; suppress unrelated strings (e.g. "eww").
        legacy = str(val(f"tec_{column}_{index}") or "").strip().lower()
        if legacy in {"good", "fair", "medium"}:
            return legacy.title() if legacy == column else ""
        return ""

    def skill_row(label, index):
        return [label, skill_rating(index, "good"), skill_rating(index, "fair"), skill_rating(index, "medium")]

    malaysia_values = skill_row("B. Malaysia", 1)
    english_values = skill_row("English", 2)
    others_values = skill_row("Others", 4)

    # Licence classes follow the original TecForte form: all 13 classes appear
    # across one full-width row, with a tick only beside the candidate's choices.
    license_raw = val("driving_licence_classes_a_b_b1_b2_c_d_e_e1_e2_f_g_h_i") or ""
    if isinstance(license_raw, (list, tuple, set)):
        license_text = " ".join(str(item) for item in license_raw).upper()
    else:
        license_text = str(license_raw).strip().upper()
    valid_classes = ["A", "B", "B1", "B2", "C", "D", "E", "E1", "E2", "F", "G", "H", "I"]
    license_tokens = set(re.findall(r"(?<![A-Z0-9])[A-I](?:[1-2])?(?![A-Z0-9])", license_text))
    # Also support individual checkbox fields (e.g. driving_license_a, ...).
    for code in valid_classes:
        candidates = [
            f"driving_license_{code.casefold()}", f"driving_licence_{code.casefold()}",
            f"tec_driving_license_{code.casefold()}", f"tec_driving_licence_{code.casefold()}",
            f"driving_license_class_{code.casefold()}", f"driving_licence_class_{code.casefold()}",
        ]
        if any(str(fields.get(candidate, "")).strip().casefold() in {"1", "true", "yes", "on", "checked", code.casefold()} for candidate in candidates):
            license_tokens.add(code)
    license_row = ["Driving License"] + [
        ("✓" if code in license_tokens else "") + code for code in valid_classes
    ]

    # Others is a custom label if provided; otherwise it remains the fixed label.
    custom_other = str(val("tec_language___computer___software_4") or val("Others") or "").strip()
    if custom_other:
        others_values[0] = custom_other
    language = [malaysia_values, english_values, others_values]

    english_years = {}
    for field_key, field_value in fields.items():
        field_key = str(field_key)
        if not field_key.startswith("tec_year_") or field_key.startswith((
            "tec_year_activities_", "tec_year_activity_", "tec_year_extracurricular_",
            "tec_year_of_activities_", "tec_year_extra_curricular_",
            "tec_year_extracurricular_activity_"
        )):
            continue
        match = re.search(r"(\d+)$", field_key)
        if match and int(match.group(1)) in (1, 2, 3) and _nonempty(field_value):
            english_years[int(match.group(1))] = field_value
    english_exams = _indexed_row_map("tec_exam_")
    english_courses = _indexed_row_map("tec_course_title_")
    english_grades = _indexed_row_map("tec_grade_received_")
    english_test_rows = [
        [year, english_exams.get(i, ""), english_courses.get(i, ""), english_grades.get(i, "")]
        for i, year in sorted(english_years.items())
    ]

    license_widths = [CONTENT_COL * .22] + [CONTENT_COL * .78 / len(valid_classes)] * len(valid_classes)
    license_cell_style = ParagraphStyle(
        "TecforteLicenseCell", parent=styles["value"], fontSize=6.5,
        leading=8, alignment=TA_CENTER,
    )
    license_cells = [Paragraph("<b>Driving License</b>", license_cell_style)] + [
        Paragraph(("✓ " if code in license_tokens else "") + code, license_cell_style)
        for code in valid_classes
    ]
    license_table = Table([license_cells], colWidths=license_widths, hAlign="LEFT")
    license_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.35, LINE),
        ("BACKGROUND", (0, 0), (0, 0), HEADER_BG),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 1),
        ("RIGHTPADDING", (0, 0), (-1, -1), 1),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.extend(_section(styles,"E. SKILLS/LANGUAGE",
        table(["Language/Computer/Software","Good","Fair","Medium"],language,[CONTENT_COL*.40,CONTENT_COL*.20,CONTENT_COL*.20,CONTENT_COL*.20]),
        license_table,
        Paragraph("State below the grade you received for the highest level English language test that you have taken",styles["meta"]),
        table(["Year","Exam","Course Title","Grade Received"], english_test_rows,
              [CONTENT_COL*.18,CONTENT_COL*.24,CONTENT_COL*.34,CONTENT_COL*.24]),
        logo="language.png"))

    activity_years = _indexed_row_map([
        "tec_year_activities_", "tec_activity_year_", "tec_year_activity_", "tec_extracurricular_year_",
        "tec_year_of_activities_", "tec_extra_curricular_year_", "extracurricular_year_"
    ])
    # In the original TecForte form, the three F-section Year inputs are
    # named tec_year_4, tec_year_5 and tec_year_6 (Years 1-3 belong to E).
    # Map those exact fields to F activity rows without reusing E-section years.
    for activity_index in (1, 2, 3):
        activity_year = fields.get(f"tec_year_{activity_index + 3}")
        if _nonempty(activity_year):
            activity_years[activity_index] = activity_year
    activity_names = _indexed_row_map([
        "tec_activities_", "tec_extracurricular_activity_", "tec_activity_",
        "tec_extra_curricular_activity_", "extracurricular_activity_"
    ])
    activity_ranks = _indexed_row_map([
        "tec_rank___position_", "tec_activity_rank_", "tec_rank_position_",
        "tec_rank_activities_", "tec_extra_curricular_rank_", "extracurricular_rank_"
    ])
    activity_indexes = sorted(set(activity_years) | set(activity_names) | set(activity_ranks))
    activity_rows = [
        [activity_years.get(i, ""), activity_names.get(i, ""), activity_ranks.get(i, "")]
        for i in activity_indexes
        if any(_nonempty(v) for v in (
            activity_years.get(i, ""), activity_names.get(i, ""), activity_ranks.get(i, "")
        ))
    ]
    story.extend(_section(styles,"F. EXTRA CURRICULAR ACTIVITIES IN COLLEGE/UNIVERSITY",
        table(["Year","Activities","Rank/Position"],activity_rows,[CONTENT_COL*.22,CONTENT_COL*.48,CONTENT_COL*.30]),logo="hobbies.png"))

    skill_categories=[("Database","database_"),("Programming","programming_"),("Operating Systems","operating_systems_"),("Security Tools","security_tools_"),("Network Components","network_components_"),("Server Brands","server_brands_"),("Other Hardware","other_hardware_")]
    # Draw a distinct, full-size icon for every G subsection. These are vector
    # icons, so they cannot disappear because a static image asset is missing.
    skill_icons = {category: _TecForteSkillIcon(category) for category, _ in skill_categories}
    for title,prefix in skill_categories:
        values=[]
        for i in (1,2,3):
            v=val(f"{prefix}{i}")
            values.append([str(i)+".", v or ""])
        story.extend(tsection("G. SKILLS  " + title,
            table([title, ""], values, [CONTENT_COL*.28, CONTENT_COL*.72]),
            logo=skill_icons.get(title)))

    for label,prefix in (("a) Present Employment","present"),("b) Previous Employment","previous")):
        rows=[
            ["Position:",val(prefix+"_position") or "","Since:",val(prefix+"_since") or ""],
            ["", "", "To:",val(prefix+"_to") or ""],
            ["Organisation:",val(prefix+"_organisation") or "","Last Drawn Salary:",val(prefix+"_salary") or ""],
            ["Brief description of duties and responsibilities",val(prefix+"_duties") or "","", ""],
        ]
        employment_table = table(
            ["", "", "", ""], rows,
            [CONTENT_COL*.22, CONTENT_COL*.28, CONTENT_COL*.25, CONTENT_COL*.25],
        )
        employment_table.setStyle(TableStyle([
            ("SPAN", (0, 0), (0, 1)),
            ("SPAN", (1, 0), (1, 1)),
            ("SPAN", (1, 3), (3, 3)),
            # Remove the horizontal divider between the Since/To date rows.
            ("LINEBELOW", (2, 0), (3, 0), 0.7, colors.white),
        ]))
        story.extend(tsection("H. EMPLOYMENT EXPERIENCE" if label.startswith("a)") else "H. EMPLOYMENT EXPERIENCE (continued)",
            _banner(styles,label), employment_table, logo="experience.png"))

    refs=[]
    for i in (1,2): refs.append([val(f"tec_name_{i}") or "",val(f"tec_address_{i}") or "",val(f"tec_tel_no_{i}") or ""])
    story.extend(_section(styles,"I. REFRENCES (At least two persons not related to you)",
        table(["Name","Address","Tel No:"],refs,[CONTENT_COL*.34,CONTENT_COL*.42,CONTENT_COL*.24]),logo="reference-details.png"))

    # TecForte signatures are image data URIs. Render as bounded images, not
    # Paragraph text: base64 strings otherwise create unbreakable giant rows.
    tec_signature = _macro_signature_flowable(styles, val("signature_of_applicant"),
                                               max_width=48 * mm, max_height=16 * mm)
    if tec_signature is None:
        tec_signature = Paragraph("", styles["value"])
    # TecForte-only signature headings: use dark text for readability.
    tec_signature_label = ParagraphStyle(
        "TecForteSignatureLabel", parent=styles["table_head"],
        textColor=INK, fontName="Helvetica-Bold",
    )
    tec_signature_table = Table(
        [[Paragraph("Signature of Applicant", tec_signature_label), Paragraph("Date", tec_signature_label)],
         [tec_signature, ptxt(val("declaration_date"))]],
        colWidths=[CONTENT_COL * .65, CONTENT_COL * .35], hAlign="LEFT")
    tec_signature_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), HEADER_BG),
        ("GRID", (0, 0), (-1, -1), .35, LINE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.extend(tsection("J. EMPLOYMENT PARTICULARS",
        table(["Employment Particulars","Details"],[[labels[k],val(k) or ""] for k in ["expected_salary","date_of_commencement","notice_of_termination"]],[CONTENT_COL*.48,CONTENT_COL*.52]),
        Paragraph("I hereby declare that all statements made in this application are accurate and true to the best. I agree and understand that any misstatement of materials facts herein will cause rejection and termination from the Company's employment. I authorize Tecforte Sdn Bhd where necessary to obtain from any other educational institution evidence of my academy record or seek other corroborating evidence with respect to my application.",styles["meta"]),
        tec_signature_table, logo="declaration.png"))

    if _hr_view(ctx):
        office=fields
        office_rows=[
            ["Interviewed by :",office.get("office_use_interviewed_by", ""),"Probationary period :",office.get("office_use_probationary_period", "")],
            ["Interview date :",office.get("office_use_interview_date", ""),"Salary awarded : RM",office.get("office_use_salary_awarded", "")],
            ["Job grade :",office.get("office_use_job_grade", ""),"Allowance : RM",office.get("office_use_allowance", "")],
            ["Job title :",office.get("office_use_job_title", ""),"Department / Section:",office.get("office_use_department_section", "")],
            ["Date of employment commences :",office.get("office_use_employment_commencement_date", ""),"Approved by Head of Dept. :",office.get("office_use_approved_by_head_of_department", "")],
            ["Remark :",office.get("office_use_remarks", ""),"", ""],
        ]
        story.extend(_section(styles,"FOR OFFICE USE ONLY",table(["","","",""],office_rows,[CONTENT_COL*.25]*4),
            table(["APPROVED BY","VERIFIED BY","ASSESSED BY"],[[office.get("office_use_approved_by", ""),office.get("office_use_verified_by", ""),office.get("office_use_assessed_by", "")],["","",""]],[CONTENT_COL/3]*3),logo="interview.png"))

    # Pre-employment health declaration: one continuous, consistently bordered table.
    health_questions=[
        ("a. Have you ever left, or been denied a job on health grounds?", "health_job_denied", "health_job_denied_details"),
        ("a. Conditions of the heart? High blood pressure? Heart attacks? Angina?", "health_heart", "health_heart_details"),
        ("b. Migraine or persistent headaches?", "health_migraine", "health_migraine_details"),
        ("c. Eye conditions? Restricted vision? Glaucoma? Iritis? Others?", "health_eye", "health_eye_details"),
        ("d. Ear conditions? Restricted hearing? Tinnitus? Ear infections?", "health_ear", "health_ear_details"),
        ("e. Alcohol or drug problems? Problem related to alcohol or drug usage or dependency?", "health_alcohol_drug", "health_alcohol_drug_details"),
        ("f. Mental illness and/or stress related problems? Nervous breakdown? Mental fatigue? Anxiety? Depression? Panic attacks? Significant sleep disturbance? Stress related problems? Eating disorders? Self harm? Any other conditions?", "health_mental_stress", "health_mental_stress_details"),
        ("g. Have you consulted a specialist or needed any operations other than already stated?", "health_specialist_operation", "health_specialist_operation_details"),
        ("h. Have you spent any time in hospital other than already stated?", "health_hospital", "health_hospital_details"),
        ("i. Are you receiving medical treatment at the present time?", "health_treatment", "health_treatment_details"),
        ("j. Do you take regular medication?", "health_medication", "health_medication_details"),
        ("k. Have you taken 2 dosages of Covid-19 vaccine?", "health_covid_vaccine", "health_covid_vaccine_date"),
        ("l. Have you had any other health issues that have not been mentioned above or about which you would like to provide further details?", "health_other_issues", "health_other_issues_details"),
        ("m. Are you pregnant? If yes, how many months?", "health_pregnant", "health_pregnant_months"),
    ]
    health_rows=[
        ["WORK RELATED HEALTH HISTORY", "", ""],
        [health_questions[0][0], health_value("health_job_denied") or "",
         health_value("health_job_denied_details", detail=True) or ""],
        ["HEALTH RELATED HISTORY — Do you have or have you had in the past:", "", ""],
    ]
    for question, answer_key, detail_key in health_questions[1:]:
        detail = health_value(detail_key, detail=True) or val(detail_key) or ""
        answer = health_value(answer_key) or val(answer_key) or ""
        if answer_key == "health_covid_vaccine" and detail:
            detail = "If yes, please provide the vaccine date: " + str(detail)
        health_rows.append([question, answer, detail])
    leave_last=val("health_medical_leave_last_year") or ""
    leave_prev=val("health_medical_leave_year_before") or ""
    health_rows.append(["How many days medical leave taken last year & the year before?",
                        f" {leave_last} days", f" {leave_prev} days"])

    # Allow health declaration to flow naturally; a forced break was creating
    # an empty page immediately before this section in some PDFs.
    story.extend(tsection("Pre-Employment Health Declaration Form (please circle your answers)",
        table(["Question", "Answer", "If yes, give details & date"], health_rows,
              [CONTENT_COL*.56, CONTENT_COL*.14, CONTENT_COL*.30], font_size=6.8,
              spans=[(0, 0, 2, 0), (0, 2, 2, 2)], repeat_rows=1),
        logo="personal-health-metrics.png"))

    health_signature = _macro_signature_flowable(styles, val("health_declaration_signature"),
                                                 max_width=38 * mm, max_height=14 * mm)
    if health_signature is None:
        health_signature = Paragraph("", styles["value"])
    health_signature_table = Table(
        [[Paragraph("Full Name:", tec_signature_label), Paragraph("Signature:", tec_signature_label), Paragraph("Date:", tec_signature_label)],
         [ptxt(val("health_declaration_full_name")), health_signature, ptxt(val("health_declaration_date"))]],
        colWidths=[CONTENT_COL / 3] * 3, hAlign="LEFT")
    health_signature_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), HEADER_BG),
        ("GRID", (0, 0), (-1, -1), .35, LINE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.extend(tsection("Declaration - To be completed by applicant",
        Paragraph("I declare that all above declaration is accurate and to my best knowledge. If I’m found providing false info, the company has the right to terminate my employment.",styles["meta"]),
        health_signature_table, logo="personal-health-metrics.png"))

    uploaded_items=[]
    for uploaded in app.files.all().order_by("uploaded_at","id"):
        field_name=getattr(uploaded,"field_name","") or "document"
        normalized_field = re.sub(r"[^a-z0-9]", "", field_name.casefold())
        if "photo" in normalized_field and not any(x in normalized_field for x in ("signature", "signatory")):
            continue
        uploaded_items.append((labels.get(field_name,field_name.replace("_"," ").title()),uploaded))
    if uploaded_items:
        story.extend(_section(styles,"Documents Submission",_file_grid(styles,uploaded_items,columns=3,width=CONTENT_COL),logo="document-submission.png"))
    return story



# ---------------------------------------------------------------------------
# Raddish / Nevigate PDF renderers
# ---------------------------------------------------------------------------
# These two forms are stored in their own application-data sections.  Do not
# send them through the MacroKiosk renderer: that renderer intentionally uses
# Macro-specific labels and fields.

RADDISH_ADDRESS = (
    "1-15-13A, Plaza Bukit Jalil (Aurora SOVO),<br/>"
    "No. 1 Persiaran Jalil 1, Bandar Bukit Jalil,<br/>"
    "57000 Kuala Lumpur, Malaysia"
)

NEVIGATE_ADDRESS = (
    "A-15-16 Menara UOA,<br/>"
    "No. 5, Jalan Bangsar Utama 1,<br/>"
    "59000 Kuala Lumpur, Malaysia"
)


def _company_logo_wordmark(styles, kind):
    """Render the dedicated Raddish/Nevigate logo asset in the PDF header."""
    logo_name = (
        "nevigate_connecting_you_globally_logo.png"
        if kind == "nevigate"
        else "raddish_technology_logo.png"
    )
    logo_path = IMAGES_DIR / logo_name
    if logo_path.exists():
        # Always rasterize and proportionally scale the uploaded logo before
        # putting it into the header table.  Passing the source image directly
        # to ReportLab can make the table use the image's intrinsic pixel
        # height, which causes a huge row and a LayoutError.
        max_width = 62 * mm if kind == "nevigate" else 68 * mm
        max_height = 24 * mm
        return _scaled_image(str(logo_path), max_width, max_height)

    # Fallback if the asset is temporarily missing.
    if kind == "nevigate":
        name_style = ParagraphStyle(
            "NevigateLogoName", parent=styles["brand"], fontName="Helvetica-Bold",
            fontSize=22, leading=21, textColor=colors.HexColor("#1769aa"),
            alignment=TA_LEFT, spaceAfter=0,
        )
        tagline_style = ParagraphStyle(
            "NevigateTagline", parent=styles["muted"], fontName="Helvetica-Oblique",
            fontSize=8.5, leading=10, textColor=colors.HexColor("#6b7280"),
            alignment=TA_LEFT,
        )
        return Table(
            [[Paragraph("NEVIGATE", name_style)],
             [Paragraph("Connecting You Globally", tagline_style)]],
            colWidths=[58 * mm],
        )

    name_style = ParagraphStyle(
        "RaddishLogoName", parent=styles["brand"], fontName="Helvetica-Bold",
        fontSize=15, leading=17, textColor=colors.HexColor("#1f4e79"),
        alignment=TA_LEFT, spaceAfter=0,
    )
    sub_style = ParagraphStyle(
        "RaddishLogoSub", parent=styles["muted"], fontName="Helvetica-Bold",
        fontSize=7.5, leading=9, textColor=colors.HexColor("#6b7280"),
        alignment=TA_LEFT,
    )
    return Table(
        [[Paragraph("RADDISH TECHNOLOGY", name_style)],
         [Paragraph("SDN BHD", sub_style)]],
        colWidths=[68 * mm],
    )

def _brand_header_raddish_nevigate(styles, kind, position_applied="", fields=None, passport_photo=None):
    if kind == "nevigate":
        # Original Nevigate first-page composition: logo at upper-left, centred
        # form title/confidentiality, then one bordered particulars box with
        # the three metadata rows on the left and passport photo on the right.
        logo = _company_logo_wordmark(styles, "nevigate")
        title_style = ParagraphStyle(
            "NevigatePdfTitle", fontName="Helvetica-Bold", fontSize=13,
            leading=15, alignment=TA_CENTER, textColor=INK, spaceBefore=0, spaceAfter=1,
        )
        confidential_style = ParagraphStyle(
            "NevigateConfidential", fontName="Helvetica-Bold", fontSize=8.5,
            leading=10, alignment=TA_CENTER, textColor=colors.black, spaceAfter=5,
        )
        header_top = Table([[logo]], colWidths=[170 * mm], hAlign="LEFT")
        header_top.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        meta_style = ParagraphStyle(
            "NevigateMetaValue", parent=styles["value"], fontSize=8.5, leading=11,
            textColor=colors.black,
        )
        photo = _nevigate_photo_flowable(
            passport_photo, max_width=27 * mm, max_height=35 * mm
        )
        if photo is None:
            photo = Paragraph(
                "PLEASE ATTACH<br/>A RECENT<br/>PASSPORT SIZE<br/>PHOTOGRAPH<br/>OF YOURSELF",
                ParagraphStyle("NevigatePhotoPlaceholder", parent=styles["muted"],
                               fontSize=7.2, leading=8.5, alignment=TA_CENTER, textColor=colors.black)
            )
        photo_box = Table([[photo]], colWidths=[27 * mm], rowHeights=[35 * mm])
        photo_box.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), .55, colors.black),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 1),
            ("RIGHTPADDING", (0, 0), (-1, -1), 1),
            ("TOPPADDING", (0, 0), (-1, -1), 1),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ]))
        meta_rows = [
            [Paragraph("<b>Position applied for:</b>", meta_style),
             Paragraph(_escape(position_applied or ""), meta_style), photo_box],
            [Paragraph("<b>Head Office/Branch:</b>", meta_style),
             Paragraph("Kuala Lumpur, Malaysia", meta_style), ""],
            [Paragraph("<b>Company Name:</b>", meta_style),
             Paragraph("Nevigate Sdn Bhd", meta_style), ""],
        ]
        meta_box = Table(meta_rows, colWidths=[43 * mm, 96 * mm, 31 * mm],
                         rowHeights=[13 * mm, 13 * mm, 13 * mm], hAlign="LEFT")
        meta_box.setStyle(TableStyle([
            ("SPAN", (2, 0), (2, 2)),
            ("BOX", (0, 0), (-1, -1), .6, colors.black),
            ("INNERGRID", (0, 0), (1, -1), .4, colors.black),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (2, 0), (2, 2), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        return [header_top,
                Paragraph("EMPLOYMENT APPLICATION FORM", title_style),
                Paragraph("STRICTLY PRIVATE AND CONFIDENTIAL", confidential_style),
                meta_box, Spacer(1, 5 * mm)]

    # Raddish-only header matching the original RTSB form.
    top_style = ParagraphStyle("RaddishTopLine", parent=styles["muted"], fontName="Helvetica-Bold", fontSize=8.2, leading=9.5, textColor=INK)
    confidential_style = ParagraphStyle(
        "RaddishConfidential", parent=top_style, fontSize=8.0, leading=9.5,
        alignment=TA_RIGHT, wordWrap=None
    )
    # Keep the company name and confidentiality text on one straight line,
    # with the confidentiality text ending exactly above the passport-photo box.
    # Keep both texts on one line and use the exact same right column width
    # as the passport-photo box below, so their right edges align cleanly.
    top_row = Table(
        [[Paragraph("RADDISH TECHNOLOGY SDN BHD (1090126-D)", top_style),
          Paragraph("PRIVATE &amp; CONFIDENTIAL", confidential_style)]],
        # Keep the confidential text on ONE line and place its right edge
        # exactly above the right edge of the passport-photo box below.
        # The photo box is 31 mm wide and ends at 185 mm from the page left,
        # so the header uses the same 185 mm right edge with a wider text cell.
        colWidths=[130 * mm, 40 * mm], rowHeights=[8.5 * mm], hAlign="LEFT"
    )
    top_row.setStyle(TableStyle([("VALIGN", (0,0), (-1,-1), "TOP"), ("LEFTPADDING", (0,0), (-1,-1), 0), ("RIGHTPADDING", (0,0), (-1,-1), 0), ("TOPPADDING", (0,0), (-1,-1), 0), ("BOTTOMPADDING", (0,0), (-1,-1), 0)]))

    logo = _company_logo_wordmark(styles, "raddish")
    photo_content = None
    if passport_photo:
        try:
            photo_content = _file_flowable(styles, passport_photo, max_width=27 * mm, max_height=35 * mm)
        except Exception:
            photo_content = None
    if photo_content is None:
        photo_content = Spacer(1, 1)
    photo_box = Table([[photo_content]], colWidths=[31 * mm], rowHeights=[39 * mm], hAlign="RIGHT")
    photo_box.setStyle(TableStyle([("BOX", (0,0), (-1,-1), 0.7, colors.HexColor("#555555")), ("VALIGN", (0,0), (-1,-1), "MIDDLE"), ("ALIGN", (0,0), (-1,-1), "CENTER"), ("LEFTPADDING", (0,0), (-1,-1), 1), ("RIGHTPADDING", (0,0), (-1,-1), 1), ("TOPPADDING", (0,0), (-1,-1), 1), ("BOTTOMPADDING", (0,0), (-1,-1), 1)]))
    logo_photo_row = Table([[logo, photo_box]], colWidths=[139 * mm, 31 * mm], hAlign="LEFT")
    logo_photo_row.setStyle(TableStyle([("VALIGN", (0,0), (-1,-1), "TOP"), ("LEFTPADDING", (0,0), (-1,-1), 0), ("RIGHTPADDING", (0,0), (-1,-1), 0), ("TOPPADDING", (0,0), (-1,-1), 2), ("BOTTOMPADDING", (0,0), (-1,-1), 1)]))

    address_style = ParagraphStyle("RaddishOriginalAddress", parent=styles["muted"], fontSize=7.2, leading=8.5, textColor=INK, alignment=TA_LEFT)
    address_box = Table([[Paragraph(RADDISH_ADDRESS, address_style)]], colWidths=[96 * mm], hAlign="LEFT")
    address_box.setStyle(TableStyle([("BOX", (0,0), (-1,-1), 0.6, colors.HexColor("#555555")), ("VALIGN", (0,0), (-1,-1), "MIDDLE"), ("LEFTPADDING", (0,0), (-1,-1), 4), ("RIGHTPADDING", (0,0), (-1,-1), 4), ("TOPPADDING", (0,0), (-1,-1), 3), ("BOTTOMPADDING", (0,0), (-1,-1), 3)]))

    title_style = ParagraphStyle("RaddishPdfTitle", fontName="Helvetica-Bold", fontSize=13, leading=16, alignment=1, textColor=INK, spaceBefore=3, spaceAfter=3)
    header_parts = [top_row, logo_photo_row, address_box, Spacer(1, 2 * mm), Paragraph("JOB APPLICATION FORM", title_style)]
    if str(position_applied or "").strip():
        label_style = ParagraphStyle("RaddishPositionLabel", parent=styles["label"], fontName="Helvetica-Bold", fontSize=8.5, leading=10, textColor=colors.HexColor("#0b7a75"))
        value_style = ParagraphStyle("RaddishPositionValue", parent=styles["value"], fontSize=9, leading=12, textColor=INK)
        position_box = Table([[Paragraph("Application For Employment as :", label_style), Paragraph(_escape(position_applied), value_style)]], colWidths=[58 * mm, 112 * mm], hAlign="LEFT")
        position_box.setStyle(TableStyle([("BOX", (0,0), (-1,-1), 0.6, LINE), ("VALIGN", (0,0), (-1,-1), "MIDDLE"), ("LEFTPADDING", (0,0), (-1,-1), 7), ("RIGHTPADDING", (0,0), (-1,-1), 7), ("TOPPADDING", (0,0), (-1,-1), 4), ("BOTTOMPADDING", (0,0), (-1,-1), 4)]))
        header_parts.append(position_box)
    return KeepTogether(header_parts)


def _human_pdf_label(key):
    key = str(key or "").strip()
    # The application forms use DOM-order suffixes for repeated controls.
    # Keep the original field meaning while making the stored key readable.
    key = re.sub(r"__(\d+)$", r" (\1)", key)
    key = re.sub(r"_(\d+)$", r" \1", key)
    key = key.replace("___", " / ").replace("__", " / ").replace("_", " ")
    return key.strip().title()


def _raddish_nevigate_data(app, slug):
    raw = app.data if isinstance(app.data, dict) else {}
    section = raw.get(f"{slug}_application")
    return section if isinstance(section, dict) else raw


def _find_nevigate_passport_photo(app, ctx):
    """Return only the image uploaded through Nevigate's passport-photo control."""
    files_by_field = ctx.get("files_by_field") or {}

    # Confirmed from Nevigate Saved Files: the passport-photo control is stored
    # under this generated field name by the existing form JavaScript.
    photo = _first_file(files_by_field, "nevigate_passport_size_photo", "upload_upload_1")
    if photo:
        return photo

    # Some callers build files_by_field differently; check the saved upload
    # records by their exact field_name, never by image dimensions or order.
    try:
        uploaded_files = list(app.files.all().order_by("uploaded_at", "id"))
    except Exception:
        uploaded_files = list(ctx.get("uploaded_files") or [])

    for uploaded in uploaded_files:
        if str(getattr(uploaded, "field_name", "") or "").strip().casefold() in {"nevigate_passport_size_photo", "upload_upload_1"}:
            if Path(_uploaded_name(uploaded)).suffix.casefold() in IMAGE_EXTS:
                return uploaded

    # Do not substitute another uploaded image if this field is absent.
    return None

def _is_nevigate_passport_photo(uploaded):
    def normalized(value):
        return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())
    field = normalized(getattr(uploaded, "field_name", ""))
    filename = normalized(_uploaded_name(uploaded))
    if any(token in field or token in filename for token in ("signature", "signatory", "pdpa")):
        return False
    return (
        "nevigatepassportsizephoto" in field or "uploadupload1" in field
        or any(token in field or token in filename for token in (
            "passportphoto", "passportsizephoto", "recentpassport",
            "nevigatepassportphoto", "candidatephoto", "passportphotograph",
            "passportsizephotograph", "recentphotograph", "applicantphoto",
            "photograph", "uploadphoto", "profilephoto",
        ))
    )


def _build_raddish_nevigate(styles, app, ctx, slug):
    """Render Raddish/Nevigate PDFs using the source HTML section structure."""
    fields = _raddish_nevigate_data(app, slug)
    story = []
    section_width = 170 * mm
    field_labels = fields.get("_field_labels", {}) if isinstance(fields.get("_field_labels", {}), dict) else {}

    raddish_sections = [
        ("Personal Information", "personal-details.png"),
        ("Family Information (Parents, Brothers. Sisters, Spouse, Children)", "family.png"),
        ("Education", "college.png"),
        ("Other Academic or Professional Qualifications (Including training courses attended)", "education.png"),
        ("Professional Memberships (Technical, Professional or Occupation Training etc...)", "membership.png"),
        ("Language Proficiency", "language.png"),
        ("Employment History", "experience.png"),
        ("Briefly Describe Your Current / Most Recent Job Role & Responsibilities", "project-briefing.png"),
        ("Reference Details", "reference-details.png"),
        ("Leisure Activities", "jogging.png"),
        ("Additional Information", "information.png"),
        ("Other Information", "others.png"),
        ("Applicant Declaration", "declaration.png"),
    ]
    nevigate_sections = [
        ("Personal Information", "personal-details.png"),
        ("Family Information (Parents, Brothers. Sisters, Spouse, Children)", "family.png"),
        ("Education", "college.png"),
        ("Technical / Professional Qualification", "education.png"),
        ("Membership of Professional Bodies, Societies, Clubs, Associations, Resident's and Other Committees.", "membership.png"),
        ("Activities / Interest / Hobbies", "hobbies.png"),
        ("Language / Dialects", "language.png"),
        ("Computer / Software Skills", "computer.png"),
        ("Awards", "trophy.png"),
        ("Employment History", "experience.png"),
        ("Notice Period", "calendar.png"),
        ("References Details", "reference-details.png"),
        ("Additional Information", "others.png"),
        ("Applicant Declaration", "declaration.png"),
        ("Nevigate Personal Data Consent for Job Applicants", "backgroundcheck.png"),
    ]
    sections = nevigate_sections if slug == "nevigate" else raddish_sections

    def norm(value):
        return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()

    def value_for(key):
        value = fields.get(key)
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(item) for item in value if str(item).strip())
        return value

    def label_for(key):
        return str(field_labels.get(key) or _human_pdf_label(key)).strip()

    def section_for(label, key):
        label_norm, key_norm = norm(label), norm(key)
        combined = f"{label_norm} {key_norm}"

        # Explicit section prefixes in the saved labels take priority over
        # generic words such as "qualification", "name", or "address".
        for idx, (title, _) in enumerate(sections):
            title_norm = norm(title)
            if title_norm and (label_norm == title_norm or label_norm.startswith(title_norm + " ")):
                return idx

        if slug == "nevigate":
            compact_key = re.sub(r"^repeat\d+_row\d+_", "", str(key), flags=re.I)
            compact_key = re.sub(r"__\d+$", "", compact_key).casefold()
            if compact_key.startswith("technical_"):
                return 3
            if compact_key.startswith("membership_"):
                return 4
            if compact_key.startswith("computer_skill_") or compact_key == "software_experience":
                return 7
            if compact_key in {"spouse_name", "spouse_age", "spouse_occupation", "spouse_contact",
                               "father_name", "father_age", "father_occupation", "father_contact",
                               "mother_name", "mother_age", "mother_occupation", "mother_contact",
                               "children_name", "children_age", "children_occupation", "children_contact",
                               "siblings_name", "siblings_age", "siblings_occupation", "siblings_contact"}:
                return 1
        if slug == "nevigate" and re.match(r"ref[12]", key_norm):
            return 11
        if slug == "nevigate" and (
            label_norm in {"address", "designation", "starting salary", "last drawn salary"}
            or "company name principal activities" in label_norm
        ):
            return 9
        if slug == "nevigate" and any(token in combined for token in (
            "epf no", "epf number", "income tax", "socso", "height cm", "weight kg"
        )):
            return 0
        if slug == "nevigate" and any(token in combined for token in (
            "other useful information", "type car motorcycle", "if yes please",
            "if no please", "own transport"
        )):
            return 12
        if slug == "nevigate" and re.search(r"^field_(?:yes|no)_", str(key).lower()) and "education" not in label_norm and "computer" not in label_norm and "language" not in label_norm:
            return 12
        if slug == "nevigate" and (
            "application for employment as" in label_norm
            or any(x in label_norm for x in ("position applied for", "head office branch", "company name"))
            and any(x in label_norm for x in ("application", "position applied", "head office", "company name"))
        ):
            return 0
        if slug == "nevigate" and any(x in combined for x in ("pdpa", "consent signature", "consent name", "consent date")):
            return len(sections) - 1
        if any(x in combined for x in ("applicant declaration", "declaration date", "declaration signature")):
            return sections.index(("Applicant Declaration", "declaration.png"))
        if slug == "nevigate" and any(x in combined for x in ("please tick and attached", "recent passport size photograph", "degree diploma certificates", "transcripts of secondary university results")):
            return sections.index(("Applicant Declaration", "declaration.png"))
        if slug == "nevigate" and "personal particulars" in combined:
            return 0

        if any(x in combined for x in ("family information", "father", "mother", "spouse", "siblings", "brother", "sister", "children")):
            return 1
        # Keep reference contact fields out of Personal Information even when
        # their labels contain generic terms such as email, phone or name.
        if slug == "raddish" and any(x in combined for x in ("reference", "referee")):
            return 8
        if slug == "raddish" and (
            any(x in combined for x in (
                "full name", "first name", "name as in nric", "applicant name",
                "home address", "correspondence address", "permanent address",
                "telephone", "phone number", "contact number", "mobile number",
                "date of birth", "dob", "age", "nric", "identity card", "ic number",
                "passport", "epf", "socso", "email", "nationality", "marital status",
                "religion", "race",
            )) or (
                "name" in combined and not any(x in combined for x in (
                    "employer", "father", "mother", "spouse", "children", "family",
                    "reference", "referee", "signature", "occupation",
                ))
            )
        ):
            return 0
        if slug == "nevigate" and (
            any(x in combined for x in ("computer", "software", "usage level", "software experience"))
            or (str(key).startswith("field_") and any(x in norm(label) for x in ("microsoft word", "microsoft excel", "microsoft power point", "microsoft access", "email internet")))
        ):
            return 7
        if slug != "nevigate" and any(x in combined for x in ("computer", "software", "usage level", "software experience")):
            return 0
        if slug == "nevigate":
            if any(x in combined for x in ("membership", "society", "association", "committee")): return 4
            if any(x in combined for x in ("activity", "interest", "hobbies", "leisure")): return 5
            if any(x in combined for x in ("language", "dialect", "proficiency")): return 6
            if "award" in combined or "scholarship" in combined or "prize" in combined: return 8
            if any(x in combined for x in (
                "employment history", "employer", "job designation", "designation joining",
                "designation leaving", "joining designation", "leaving designation",
                "designation 1", "designation 2", "date from", "date to", "reasons for leaving",
            )): return 9
            if any(x in combined for x in ("notice period", "availability", "notice")): return 10
            if any(x in combined for x in (
                "reference", "referee", "acquaintance", "acquainted",
                "years known", "period known", "duration known",
            )): return 11
            if any(x in combined for x in (
                "additional information", "salary expected", "career goal", "transport", "travel",
                "criminal record", "warning letter", "medical treatment", "friends or relatives",
                "friends working", "relatives working", "name of friend", "name of relative",
            )): return 12
            if any(x in combined for x in ("technical professional qualification", "qualification", "training course", "certificate")): return 3
            if any(x in combined for x in ("education", "college", "university", "school", "academic")): return 2
        else:
            if any(x in combined for x in ("professional membership", "membership", "society", "association", "committee")): return 4
            # Raddish language fields may store Oral/Written proficiency under
            # labels or keys that do not repeat the word "Language".
            if any(x in combined for x in ("language", "dialect", "proficiency")) or (
                slug == "raddish" and (
                    any(x in combined for x in ("oral", "spoken", "speaking", "written", "writing"))
                    or re.search(r"\bfield\s+(fair|good|excellent)\s+\d+\b", key_norm)
                    or key_norm.startswith("others")
                )
            ): return 5
            # Reference Details must be classified before generic words such as
            # "employer", "name", "email" or "phone" are treated as employment data.
            if any(x in combined for x in ("reference", "referee", "reference 1", "reference 2")): return 8
            if any(x in combined for x in ("job role", "current most recent job", "briefly describe")): return 7
            if any(x in combined for x in (
                "employment history", "employer", "job designation", "date from", "date to",
                "reasons for leaving", "company name", "name of employer", "job title",
                "position held", "nature of work", "responsibilities", "accountabilities",
                "last drawn salary", "salary drawn", "reason for leaving", "employment period",
            )) or re.search(r"(employment|employer|work history|work experience|job history|company name|job title|designation|date from|date to|reason for leaving|salary drawn|position held)", key_norm): return 6
            if any(x in combined for x in ("leisure", "hobbies", "interest", "activities")): return 9
            if any(x in combined for x in ("additional information", "additional info")): return 10
            if any(x in combined for x in (
                "other information", "salary expected", "career goal", "transport", "travel",
                "criminal record", "warning letter", "medical treatment", "raddish technology",
                "friends or relatives", "serious offence", "found guilty", "dismissed from any employment",
                "serious illness", "successful for this position", "successful appointed",
            )): return 11
            if any(x in combined for x in ("other academic", "training course", "professional qualification")): return 3
            if any(x in combined for x in ("education", "college", "university", "school", "academic")): return 2

        if any(x in combined for x in (
            "personal information", "name as in nric", "nric", "passport",
            "date of birth", "place of birth", "email address", "nationality",
            "home address", "residence address", "residence contact", "mobile number",
            "gender", "religion", "race", "marital status",
        )):
            return 0
        # Do not silently dump an unrecognised field into Personal Information.
        return None

    grouped = [[] for _ in sections]
    language_table = None
    language_keys = set()

    if slug == "nevigate":
        # Reproduce the HTML's five-row Language / Dialects matrix. The source
        # page stores language names in `others*` keys and Oral/Written levels
        # in `field_*` keys labelled Good, Average, or Limited.
        ordered = [
            (key, str(field_labels.get(key) or ""), value_for(key))
            for key in fields
            if not str(key).startswith("_")
        ]
        lang_names = [
            (key, value) for key, label, value in ordered
            if key.startswith("others") and norm(label).startswith("language dialects")
        ]
        levels = ("good", "average", "limited")
        for key, _, _ in ordered:
            label = norm(field_labels.get(key) or "")
            suffix = re.search(r"_(\d+)$", str(key))
            number = int(suffix.group(1)) if suffix else -1
            is_language_rating = (
                "language dialect" in label
                and re.search(r"\b(good|average|limited)$", label)
            )
            if (key.startswith("others") and "language dialect" in label) or (
                key.startswith("field_") and (is_language_rating or 24 <= number <= 53)
            ):
                language_keys.add(key)

        levels = ("good", "average", "limited")
        language_levels = {row: {0: [], 1: []} for row in range(5)}
        for key, _, value in ordered:
            suffix = re.search(r"_(\d+)$", str(key))
            number = int(suffix.group(1)) if suffix else -1
            if not (key.startswith("field_") and 24 <= number <= 53):
                continue
            offset = number - 24
            row_index = offset // 6
            col_index = (offset % 6) // 3
            rating = levels[offset % 3].title()
            checkbox_value = value
            if isinstance(checkbox_value, (list, tuple, set)):
                checkbox_value = next((part for part in reversed(list(checkbox_value)) if str(part).strip()), "")
            if str(checkbox_value or "").strip().casefold() in {"true", "1", "yes", "on", "checked", "selected", "option1", "✓", "✔"}:
                language_levels[row_index][col_index].append(rating)

        language_head = ParagraphStyle(
            "NevigateLanguageHead", parent=styles["value"],
            fontName="Helvetica-Bold", fontSize=7.2, leading=8.5,
            textColor=colors.black, alignment=TA_CENTER,
        )
        language_rows = [[
            Paragraph("Languages / Dialects", language_head),
            Paragraph("Spoken", language_head), "", "",
            Paragraph("Written", language_head), "", "",
        ], [
            Paragraph("", language_head),
            Paragraph("Good", language_head),
            Paragraph("Average", language_head),
            Paragraph("Limited", language_head),
            Paragraph("Good", language_head),
            Paragraph("Average", language_head),
            Paragraph("Limited", language_head),
        ]]
        for row_index in range(5):
            language_name = lang_names[row_index][1] if row_index < len(lang_names) else ""
            spoken = language_levels[row_index][0]
            written = language_levels[row_index][1]
            language_rows.append([
                Paragraph(_escape(language_name), styles["value"]),
                Paragraph("✓" if "Good" in spoken else "", styles["value"]),
                Paragraph("✓" if "Average" in spoken else "", styles["value"]),
                Paragraph("✓" if "Limited" in spoken else "", styles["value"]),
                Paragraph("✓" if "Good" in written else "", styles["value"]),
                Paragraph("✓" if "Average" in written else "", styles["value"]),
                Paragraph("✓" if "Limited" in written else "", styles["value"]),
            ])
        language_table = Table(language_rows, colWidths=[section_width * .22] + [section_width * .13] * 6,
                               repeatRows=2, hAlign="LEFT")
        language_table.setStyle(TableStyle([
            ("SPAN", (1, 0), (3, 0)), ("SPAN", (4, 0), (6, 0)),
            ("BACKGROUND", (0, 0), (-1, -1), colors.white),
            ("TEXTCOLOR", (0, 0), (-1, -1), colors.black),
            ("BOX", (0, 0), (-1, -1), .55, colors.black),
            ("INNERGRID", (0, 0), (-1, -1), .35, colors.black),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (1, 1), (-1, -1), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))



    def family_matrix(items):
        """Render family values using the same label-occurrence mapping as the Nevigate HTML."""
        # The source form stores each relation under its own label, while Age,
        # Occupation and Contact Number are repeated fields. Match the HTML's
        # familyOrder exactly; never split a candidate-entered value on commas.
        by_label = {}
        for label, answer in items:
            key = norm(label)
            if key.startswith("family information "):
                key = key[len("family information "):]
            if key in {"children", "child"}:
                key = "childrens"
            if key in {"brother", "sister", "sibling"}:
                key = "siblings"
            by_label.setdefault(key, []).append(str(answer or "").strip())

        def take(label, occurrence=0):
            values = by_label.get(label, [])
            return values[min(occurrence, len(values)-1)] if values else ""

        family_order = [
            ("spouse", "Spouse", 0),
            ("father", "Father", 1),
            ("mother", "Mother", 2),
            ("childrens", "Children", 3),
            ("siblings", "Siblings", 4),
        ]
        rows = []
        for key, display, occurrence in family_order:
            name = take(key)
            age = take("age", occurrence)
            occupation = take("occupation", occurrence)
            contact = take("contact number", occurrence)
            rows.append([display, name, age, occupation, contact])

        family_head = ParagraphStyle(
            "NevigateFamilyHead", parent=styles["value"],
            fontName="Helvetica-Bold", fontSize=7.5, leading=9,
            textColor=colors.black, alignment=TA_CENTER,
        )
        header = [Paragraph(x, family_head) for x in ("", "Name", "Age", "Previous/Present Occupation", "Contact No.")]
        data = [header] + [[Paragraph(_escape(v), styles["value"]) for v in row] for row in rows]
        table = Table(data, colWidths=[section_width * .16, section_width * .22, section_width * .10,
                                      section_width * .24, section_width * .28],
                      repeatRows=1, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.white),
            ("TEXTCOLOR", (0, 0), (-1, -1), colors.black),
            ("BOX", (0, 0), (-1, -1), .55, colors.black),
            ("INNERGRID", (0, 0), (-1, -1), .35, colors.black),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        return table

    def raddish_family_matrix(items):
        """Map Raddish family names plus repeated Age/Occupation fields in form order."""
        relation_order = ["Spouse", "Father", "Mother", "Children"]
        records = {name: {"name": "", "age": "", "occupation": ""} for name in relation_order}
        repeated_age, repeated_occupation = [], []
        for item in items:
            label, answer = str(item[0] or ""), str(item[1] or "")
            key = str(item[2]) if len(item) > 2 else ""
            full_label = str(item[3]) if len(item) > 3 else label
            ln = f"{norm(label)} {norm(key)} {norm(full_label)}"
            short = norm(label)
            if not answer.strip() or answer.strip() in {"—", "true", "false"}:
                continue
            if short == "age" or re.search(r"\bfamily information age\b", ln):
                repeated_age.append(answer)
                continue
            if "occupation" in short or "occupation" in ln:
                repeated_occupation.append(answer)
                continue
            relation = next((name for name in relation_order
                             if re.search(rf"\b{name.lower()}\b", ln)), None)
            if relation and ("name" in ln or short == relation.lower()):
                records[relation]["name"] = answer
        # The source Raddish form repeats these fields in this exact order:
        # father, mother, spouse, children, brothers, sisters.
        family_occurrence = {"Father": 0, "Mother": 1, "Spouse": 2, "Children": 3}
        for relation in relation_order:
            pos = family_occurrence[relation]
            if pos < len(repeated_age): records[relation]["age"] = repeated_age[pos]
            if pos < len(repeated_occupation): records[relation]["occupation"] = repeated_occupation[pos]
        rows = [[name, records[name]["name"], records[name]["age"], records[name]["occupation"]]
                for name in relation_order]
        rows.extend([["", "", "", ""] for _ in range(4)])
        header = [Paragraph(x, raddish_head_style) for x in
                  ("Relations", "Name", "Age", "Present/Previous Occupation")]
        data = [header] + [[Paragraph(raddish_safe(v), styles["value"]) for v in row] for row in rows]
        table = Table(data, colWidths=[section_width * .13, section_width * .32,
                                      section_width * .10, section_width * .45],
                      rowHeights=[None] + [22] * len(rows),
                      repeatRows=1, hAlign="LEFT", splitByRow=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.white),
            ("BOX", (0, 0), (-1, -1), .55, LINE),
            ("INNERGRID", (0, 0), (-1, -1), .35, LINE),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        return table

    def raddish_language_matrix(items):
        """Render the Raddish Oral/Written matrix from actual saved field keys and labels."""
        fixed_languages = ["Bahasa Malaysia", "English", "Mandarin"]
        custom_languages = {}
        checked = {}
        rating_words = ("fair", "good", "excellent")
        aliases = {
            "bm": 0, "bahasa malaysia": 0, "malay": 0,
            "en": 1, "english": 1, "mandarin": 2, "chinese": 2,
            "other1": 3, "other 1": 3, "other2": 4, "other 2": 4,
        }

        def values(value):
            if isinstance(value, (list, tuple, set)):
                return [str(v).strip() for v in value if str(v).strip()]
            raw = str(value or "").strip()
            if raw.startswith("[") and raw.endswith("]"):
                raw = raw[1:-1].replace("'", "").replace('"', '')
            return [v.strip() for v in re.split(r"[,;/]+", raw) if v.strip()]

        for item in items:
            label = str(item[0] or "")
            answer = item[1]
            key = str(item[2] or "") if len(item) > 2 else ""
            full_label = str(item[3] or label) if len(item) > 3 else label
            key_n = norm(key)
            haystack = norm(f"{full_label} {label} {key}")
            vals = values(answer)
            if not vals:
                continue

            # The active Raddish UI has separate radio/select fields per language and skill.
            m = re.search(r"(?:language\s+)?(bm|en|mandarin|other1|other2)\s+(oral|written)(?:\s|$)", key_n)
            if not m:
                m = re.search(r"(?:language\s+)?(bm|en|mandarin|other1|other2)\s+(oral|written)(?:\s|$)", norm(full_label))
            if m:
                lang_idx = aliases[m.group(1)]
                col_idx = 0 if m.group(2) == "oral" else 1
                for val in vals:
                    if val.casefold() not in {"false", "0", "no", "off", "none", "null", "—"}:
                        checked.setdefault((lang_idx, col_idx), set()).add(val.title())
                continue

            # Older Raddish builds store proficiency as field_fair_N / field_good_N / field_excellent_N.
            m = re.search(r"field\s+(fair|good|excellent)\s+(\d+)", key_n) or re.search(r"(fair|good|excellent)\s+(\d+)", key_n)
            if m:
                ordinal = int(m.group(2))
                if 1 <= ordinal <= 10:
                    for val in vals:
                        if val.casefold() not in {"false", "0", "no", "off", "none", "null", "—"}:
                            checked.setdefault(((ordinal - 1) // 2, (ordinal - 1) % 2), set()).add(m.group(1).title())
                continue

            # Fallback to descriptive labels: e.g. English Oral = Good.
            col_idx = 0 if any(x in haystack for x in (" oral", " spoken", " speaking")) else (
                1 if any(x in haystack for x in (" written", " writing")) else None)
            if col_idx is not None:
                lang_idx = next((idx for alias, idx in aliases.items() if alias in haystack), None)
                if lang_idx is None and any(x in haystack for x in ("other", "others")):
                    lang_idx = 3 if 3 not in custom_languages else 4
                if lang_idx is not None:
                    for val in vals:
                        if val.casefold() in rating_words:
                            checked.setdefault((lang_idx, col_idx), set()).add(val.title())
                continue

            # Custom language name controls (Others) are stored as language_other_1/2.
            if ("language other 1" in key_n or "language other1" in key_n):
                custom_index = 3
            elif ("language other 2" in key_n or "language other2" in key_n):
                custom_index = 4
            elif key_n.startswith("others") or "other language" in haystack or "others" in haystack:
                custom_index = 3 if 3 not in custom_languages else 4
            else:
                custom_index = None
            if custom_index is not None:
                name = ", ".join(v for v in vals if v.casefold() not in {"true", "false", "0", "none", "null", "—"})
                if name:
                    custom_languages[custom_index] = name

        # Current Raddish form field names are stable; read them directly as a
        # second pass so Bahasa Malaysia and Mandarin are retained even when
        # an older submission has incomplete/malformed _field_labels metadata.
        for saved_key, saved_value in fields.items():
            match = re.fullmatch(r"language_(bm|en|mandarin|other1|other2)_(oral|written)", str(saved_key or ""), re.I)
            if not match:
                continue
            language_index = aliases[match.group(1).casefold()]
            column_index = 0 if match.group(2).casefold() == "oral" else 1
            for saved_level in values(saved_value):
                normalized_level = saved_level.strip().casefold()
                if normalized_level in rating_words:
                    checked.setdefault((language_index, column_index), set()).add(normalized_level.title())
        for saved_key, language_index in (("language_other_1", 3), ("language_other_2", 4)):
            saved_name = str(fields.get(saved_key) or "").strip()
            if saved_name and saved_name.casefold() not in {"true", "false", "none", "null", "—", "-"}:
                custom_languages[language_index] = saved_name

        languages = fixed_languages + [custom_languages[i] for i in (3, 4) if i in custom_languages or any(checked.get((i, c)) for c in (0, 1))]
        order = {"Fair": 0, "Good": 1, "Excellent": 2}
        data_rows = []
        for row_idx, name in enumerate(languages):
            oral = sorted(checked.get((row_idx, 0), set()), key=lambda x: order.get(x, 9))
            written = sorted(checked.get((row_idx, 1), set()), key=lambda x: order.get(x, 9))
            data_rows.append([name, " / ".join(oral) or "—", " / ".join(written) or "—"])

        header = [Paragraph("Language / Written", raddish_head_style),
                  Paragraph("(state: fair, good, excellent) Oral", raddish_head_style),
                  Paragraph("(state: fair, good, excellent) Written", raddish_head_style)]
        data = [header] + [[Paragraph(raddish_safe(str(v)), styles["value"]) for v in row] for row in data_rows]
        table = Table(data, colWidths=[section_width * .34, section_width * .33, section_width * .33],
                      repeatRows=1, hAlign="LEFT", splitByRow=1)
        commands = [("BACKGROUND", (0, 0), (-1, 0), colors.white),
                    ("BOX", (0, 0), (-1, -1), .55, LINE),
                    ("INNERGRID", (0, 0), (-1, -1), .4, LINE),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 7),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]
        for row_no in range(2, len(data), 2):
            commands.append(("BACKGROUND", (0, row_no), (-1, row_no), colors.HexColor("#f1f1f1")))
        table.setStyle(TableStyle(commands))
        return table

    def nevigate_language_matrix():
        """Render the original two-level Spoken/Written language matrix."""
        head = ParagraphStyle("NevigateLanguageHead", parent=styles["value"],
                              fontName="Helvetica-Bold", fontSize=7.2, leading=8.5,
                              textColor=colors.black, alignment=TA_CENTER)
        header = [
            Paragraph("Languages / Dialects", head),
            Paragraph("Spoken", head), "", "",
            Paragraph("Written", head), "", "",
        ]
        subheader = [Paragraph("", head)] + [Paragraph(x, head) for x in
                    ("Good", "Average", "Limited", "Good", "Average", "Limited")]
        data = [header, subheader]
        # Language names are stored in the `others*` inputs. Checkbox fields
        # are emitted in DOM order; six consecutive controls represent Spoken
        # Good/Average/Limited followed by Written Good/Average/Limited.
        lang_names_local = [str(value_for(key) or "").strip() for key, label in field_labels.items()
                            if str(key).startswith("others") and "language" in norm(label) and str(value_for(key) or "").strip()]
        if not lang_names_local:
            lang_names_local = [
                str(value_for(key) or "").strip()
                for key in fields
                if re.match(r"^(?:others?|language|dialect)(?:[_\d]|$)", str(key).casefold())
                and str(value_for(key) or "").strip()
                and str(value_for(key) or "").strip().casefold() not in {"true", "false", "yes", "no"}
            ]
        # The form assigns generated field_* names to the unnamed language
        # checkboxes. Their numeric suffix is a global DOM counter, not a fixed
        # field_24..field_53 range, so select them by the saved section label.
        checkbox_keys = []
        for key in fields:
            if not str(key).startswith("field_"):
                continue
            saved_label = norm(field_labels.get(key) or "")
            rating_label = re.search(r"\b(good|average|limited)$", saved_label)
            match = re.search(r"_(\d+)$", str(key))
            if "language dialect" in saved_label and rating_label and match:
                checkbox_keys.append((int(match.group(1)), key))
        checkbox_keys = [key for _, key in sorted(checkbox_keys, key=lambda item: item[0])]
        # Legacy fallback for records that predate saved _field_labels.
        if not checkbox_keys:
            legacy_keys = []
            for key in fields:
                match = re.search(r"_(\d+)$", str(key))
                if str(key).startswith("field_") and match and 24 <= int(match.group(1)) <= 53:
                    legacy_keys.append((int(match.group(1)), key))
            checkbox_keys = [key for _, key in sorted(legacy_keys, key=lambda item: item[0])]

        def language_checkbox_checked(raw):
            if isinstance(raw, (list, tuple, set)):
                raw = next((part for part in reversed(list(raw)) if str(part).strip()), "")
            if isinstance(raw, bool):
                return raw
            value = str(raw or "").strip().casefold()
            return value in {"true", "1", "yes", "on", "checked", "selected", "option1", "✓", "✔"}

        for row_index in range(5):
            name = lang_names_local[row_index] if row_index < len(lang_names_local) else ""
            marks = []
            for offset in range(6):
                index = row_index * 6 + offset
                checked = index < len(checkbox_keys) and language_checkbox_checked(fields.get(checkbox_keys[index]))
                marks.append(Paragraph("✓" if checked else "", styles["value"]))
            data.append([Paragraph(_escape(name), styles["value"])] + marks)
        table = Table(data, colWidths=[section_width * .22] + [section_width * .13] * 6,
                      repeatRows=2, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("SPAN", (1, 0), (3, 0)), ("SPAN", (4, 0), (6, 0)),
            ("BACKGROUND", (0, 0), (-1, -1), colors.white),
            ("BOX", (0, 0), (-1, -1), .55, colors.black),
            ("INNERGRID", (0, 0), (-1, -1), .35, colors.black),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (1, 1), (-1, -1), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        return table

    for key, value in fields.items():
        if key in {"documents", "saved_sections", "completed_sections", "action"} or str(key).startswith("_"):
            continue
        if key in language_keys or isinstance(value, dict):
            continue
        if isinstance(value, list):
            value = ", ".join(str(v) for v in value if str(v).strip())
        label = label_for(key)
        idx = section_for(label, key)
        if idx is None:
            continue
        # Header descriptions/subheadings are presentation text, not applicant
        # answers. Never let them become Question / Answer table rows.
        label_norm = norm(label)
        if label_norm.startswith("computer software skills please indicate level of competency") or label_norm in {
            "computer software skills please indicate level of competency in computer usage",
            "awards scholarships awards prizes special recognition designations sports achievements etc",
            "additional information please provide any additional information relevant to your job application including your background employment history availability and salary expectations",
        }:
            continue
        # `_field_labels` stores values as "Section - Field". Show only the
        # field label in the table; the section heading is already printed.
        short_label = label.rsplit(" - ", 1)[-1].strip() if " - " in label else label
        if slug == "nevigate" and " - " in label:
            context_label = label.rsplit(" - ", 1)[0].strip()
            context_norm = norm(context_label)
            known_section_contexts = {norm(section_title) for section_title, _ in sections}
            if context_norm and context_norm not in known_section_contexts and not any(
                context_norm.startswith(norm(section_title)) for section_title, _ in sections
            ):
                # Table row headings are data labels (e.g. Word, Excel), while
                # card headings are already represented by the PDF section title.
                short_label = f"{context_label} — {short_label}"
        if slug == "nevigate" and isinstance(value, bool) and label_norm in {"yes", "no"}:
            display_value = label_norm.title() if value else ""
        elif slug == "nevigate" and isinstance(value, bool):
            display_value = "✓" if value else "—"
        elif slug == "nevigate" and (str(key).startswith("field_") or str(key) in {"pdpa_confirmed", "declaration_confirmed"}) and str(value).strip().casefold() in {"true", "1", "yes", "on"}:
            display_value = "✓"
        else:
            display_value = str(value) if value is not None and str(value).strip() else "—"
        if slug == "raddish":
            # Preserve each Raddish field key so repeated table rows can be
            # grouped by their saved record suffix without changing values.
            grouped[idx].append((short_label, display_value, key, label))
        else:
            grouped[idx].append((short_label, display_value))

    def section_header(title, icon_filename, subtitle=None):
        icon = _static_image(icon_filename, 18 * mm, 18 * mm)
        title_para = Paragraph(_escape(title), styles["section"])
        header_text = [title_para]
        if subtitle:
            sub_style = ParagraphStyle(
                f"{re.sub(r'[^A-Za-z0-9]', '', title)[:24]}Subheading",
                parent=styles["muted"], fontSize=8, leading=10,
                textColor=MUTED, spaceBefore=2, spaceAfter=0,
            )
            if slug == "nevigate" and title.casefold() == "awards" and "(please attach" in subtitle.casefold():
                first_line, second_line = re.split(r"(?i)(?=\(please attach)", subtitle, maxsplit=1)
                header_text.append(Paragraph(_escape(first_line.strip()), sub_style))
                header_text.append(Paragraph(_escape(second_line.strip()), sub_style))
            else:
                header_text.append(Paragraph(_escape(subtitle), sub_style))
        title_cell = Table([[item] for item in header_text], colWidths=[section_width - (21 * mm if icon else 0)])
        title_cell.setStyle(TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        hdr = Table([[icon, title_cell]] if icon else [[title_cell]],
                    colWidths=[21 * mm, section_width - 21 * mm] if icon else [section_width])
        # Keep section banners flush with the left edge of the data tables.
        # ReportLab otherwise centers these narrower nested tables in the frame.
        hdr.hAlign = "LEFT"
        # Prevent the blue section banner from being stranded at the bottom
        # of a page. The following table can still split normally if needed.
        if slug == "nevigate" or (slug == "raddish" and title == "Applicant Declaration"):
            hdr.keepWithNext = 1
        hdr.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), HEADER_BG),
            ("BOX", (0, 0), (-1, -1), 0.4, LINE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        return hdr

    def qa_table(items, width=section_width, min_body_height=None, compact=False):
        """Uniform Q&A table; optionally expand sparse page rows to use the A4 page."""
        rows = [[
            Paragraph("Question", styles["table_head"]),
            Paragraph("Answer", styles["table_head"]),
        ]]
        for question, answer in items:
            rows.append([
                Paragraph(_escape(question), styles["label"]),
                Paragraph(_escape(answer), styles["value"]),
            ])
        row_heights = None
        if min_body_height and items:
            # A standalone section (for example Activities with one short answer)
            # should not occupy only a small strip at the top of an otherwise empty page.
            # Keep all rows equal so the table remains balanced and professional.
            each = float(min_body_height) / len(items)
            row_heights = [26] + [each] * len(items)
        table = Table(rows, colWidths=[width * 0.46, width * 0.54],
                      rowHeights=row_heights, repeatRows=1, hAlign="LEFT")
        # Nevigate table padding is tuned for compact page grouping; other forms
        # retain their original table styling and spacing.
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), TEAL),
            ("BOX", (0, 0), (-1, -1), 0.55, LINE),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, LINE),
            ("BACKGROUND", (0, 1), (-1, -1), colors.white),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE" if min_body_height else "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4 if compact else 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4 if compact else 7),
            ("TOPPADDING", (0, 0), (-1, -1), 2 if compact else (4 if slug == "nevigate" else 6)),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2 if compact else (4 if slug == "nevigate" else 6)),
        ]))
        return table

    raddish_head_style = ParagraphStyle(
        "RaddishOriginalTableHead", parent=styles["table_head"],
        textColor=INK, fontName="Helvetica-Bold", fontSize=7.5,
        leading=9, alignment=TA_CENTER,
    )

    def raddish_safe(value):
        return xml_escape(str(value if value is not None else "")).replace("\n", "<br/>")

    def raddish_personal_table(items):
        """Render Raddish personal details from the saved field labels and keys."""
        entries = []
        for item in items:
            label = str(item[0] or "")
            value = str(item[1] or "")
            key = str(item[2] or "") if len(item) > 2 else ""
            full_label = str(item[3] or label) if len(item) > 3 else label
            entries.append({"label": norm(label), "full": norm(full_label),
                            "key": norm(key), "value": value.strip()})

        def usable(entry):
            return entry["value"] not in {"", "—", "Please Select", "true", "false", "none", "null"}

        def choose(*terms, exclude=(), occurrence=0):
            matches = []
            for entry in entries:
                haystack = f'{entry["label"]} {entry["full"]} {entry["key"]}'
                if usable(entry) and any(term in haystack for term in terms) and not any(x in haystack for x in exclude):
                    matches.append(entry["value"])
            return matches[occurrence] if len(matches) > occurrence else ""

        # Prefer the exact name field and avoid accidentally selecting employer,
        # referee, family-member, or signature names.
        full_name = choose("name as in nric", "full name", "applicant name", "candidate name",
                           "applicant s name", "first name",
                           exclude=("father", "mother", "spouse", "employer", "referee",
                                    "reference", "signature", "family", "child"))
        if not full_name:
            full_name = choose("name", exclude=("father", "mother", "spouse", "employer",
                                                "referee", "reference", "signature",
                                                "family", "child", "occupation"))
        home = choose("home address", "residential address", "current address")
        correspondence = choose("correspondence address", "permanent address", "mailing address")
        # The Raddish form can store the two telephone values under repeated
        # generic labels; preserve their DOM order when the labels are identical.
        home_tel = choose("home telephone", "home phone", "telephone no home", "contact number home", "mobile number home")
        correspondence_tel = choose("correspondence telephone", "correspondence phone", "telephone no correspondence", "contact number correspondence", "mobile number correspondence")
        generic_phones = []
        for entry in entries:
            haystack = f'{entry["label"]} {entry["full"]} {entry["key"]}'
            if usable(entry) and any(x in haystack for x in ("telephone", "phone number", "contact number", "mobile number")):
                if not any(x in haystack for x in ("fax", "emergency", "office")):
                    generic_phones.append(entry["value"])
        if not home_tel and generic_phones:
            home_tel = generic_phones[0]
        if not correspondence_tel and len(generic_phones) > 1:
            correspondence_tel = generic_phones[1]

        email = choose("email address", "email")
        row_specs = [
            [(('Name:', full_name), 4)],
            [(('Email Address:', email), 4)],
            [(('Home Address:', home), 2), (('Correspondence Address:', correspondence), 2)],
            [(('Telephone No:', home_tel), 2), (('Telephone No:', correspondence_tel), 2)],
            [(('Date of Birth:', choose('date of birth', 'dob')), 1),
             (('Age:', choose('age')), 1),
             (('Marital Status:', choose('marital status')), 1),
             (('Nationality:', choose('nationality')), 1)],
            [(('Religion:', choose('religion')), 2), (('Race:', choose('race')), 2)],
            [(('NRIC No:', choose('nric no', 'nric', 'mykad', 'identity card no',
                                  'identity card', 'ic no', 'ic number', 'national id')),
              2), (('Passport No:', choose('passport')), 2)],
            [(('EPF No:', choose('epf')), 2), (('SOCSO No:', choose('socso')), 2)],
        ]
        data, spans = [], []
        for row_index, spec in enumerate(row_specs):
            cells, col = ["", "", "", ""], 0
            for (label, value), span in spec:
                cells[col] = Paragraph(
                    f'<font name="Helvetica-Bold">{raddish_safe(label)}</font><br/>{raddish_safe(value)}',
                    styles["value"])
                if span > 1:
                    spans.append(("SPAN", (col, row_index), (col + span - 1, row_index)))
                col += span
            data.append(cells)
        table = Table(data, colWidths=[section_width * .25] * 4,
                      hAlign="LEFT", splitByRow=1)
        table.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), .55, LINE),
            ("INNERGRID", (0, 0), (-1, -1), .4, LINE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            *spans,
        ]))
        return table


    def raddish_grid(headings, rows, widths, body_row_height=36):
        data = [[Paragraph(raddish_safe(h), raddish_head_style) for h in headings]]
        data.extend([[Paragraph(raddish_safe(v), styles["value"]) for v in row] for row in rows])
        total_width = sum(float(w) for w in widths) or 1.0
        normalized_widths = [section_width * (float(w) / total_width) for w in widths]
        row_heights = [None] + [body_row_height] * len(rows)
        table = Table(data, colWidths=normalized_widths, rowHeights=row_heights,
                      repeatRows=1, hAlign="LEFT", splitByRow=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.white),
            ("TEXTCOLOR", (0, 0), (-1, 0), INK),
            ("BOX", (0, 0), (-1, -1), .55, LINE),
            ("INNERGRID", (0, 0), (-1, -1), .4, LINE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        return table

    def raddish_repeat_record_key(saved_key):
        """Return a stable row identity for Raddish Add More fields."""
        key = str(saved_key or "")
        repeat = re.search(r"(repeat\d+)_row(\d+)_", key, re.I)
        if repeat:
            return (repeat.group(1).lower(), int(repeat.group(2)))
        return ("base", 0)

    def raddish_education_table(items):
        """Render every Raddish education entry, including Add More rows."""
        field_map = {
            "education_institution_1": "school",
            "education_highest_standard_1": "standard",
            "education_date_joined_1": "joined",
            "education_date_graduated_1": "graduated",
        }
        records = {}
        for label, answer, *extra in items:
            key = str(extra[0] or "") if extra else ""
            compact = re.sub(r"^repeat\d+_row\d+_", "", key, flags=re.I)
            compact = re.sub(r"__\d+$", "", compact)
            target = field_map.get(compact.casefold())
            if not target:
                ln = norm(label)
                if "date joined" in ln or "date from" in ln: target = "joined"
                elif "date graduated" in ln or "date to" in ln: target = "graduated"
                elif any(x in ln for x in ("school", "institution", "college", "university")): target = "school"
                elif any(x in ln for x in ("highest standard", "certificate", "diploma", "degree", "grade")): target = "standard"
            value = str(answer or "").strip()
            if not target or not value or value in {"—", "-", "true", "false"}:
                continue
            row_key = raddish_repeat_record_key(key)
            records.setdefault(row_key, {"school": "", "joined": "", "graduated": "", "standard": ""})[target] = value
        rows = [[rec["school"], rec["joined"], rec["graduated"], rec["standard"]]
                for _, rec in sorted(records.items(), key=lambda item: (item[0][0], item[0][1]))]
        # Retain the original two writing rows when fewer entries were submitted.
        while len(rows) < 2:
            rows.append(["", "", "", ""])
        return raddish_grid(
            ["Name of School/Institution/College/University", "Date Joined (dd/mm/yy)",
             "Date Graduated (dd/mm/yy)", "Highest Standard Passed (Certificate, Diploma, Degree/Grade)"],
            rows, [.36, .16, .16, .32])

    def raddish_form_table(items, headings, widths, row_height=29):
        """Render Raddish tables with consistent fixed-height rows."""
        count = len(headings)
        values = [str(answer) for _, answer, *_ in items
                  if str(answer).strip() not in {"", "—"}]
        rows = []
        for offset in range(0, len(values), count):
            row = values[offset:offset + count]
            rows.append(row + [""] * (count - len(row)))
        # Preserve the original form's writing rows, but expand them evenly so
        # the qualification/membership page uses its available vertical space.
        minimum_rows = 5
        while len(rows) < minimum_rows:
            rows.append([""] * count)
        return raddish_grid(headings, rows, widths, body_row_height=24)


    def raddish_writing_box(items, prompt=None, height=48*mm):
        answer = next((str(v) for _, v, *_ in items if str(v).strip() not in {"", "—", "true", "false"}), "")
        content = []
        if prompt:
            content.append(Paragraph(_escape(prompt), styles["muted"]))
        content.append(Paragraph(raddish_safe(answer), styles["value"]))
        # Keep the border, but remove the large fixed blank area when the
        # candidate has only a short answer. This lets following Raddish
        # sections move upward and fills page 3 more naturally.
        text_len = len(re.sub(r"\s+", " ", answer).strip())
        compact_height = max(16 * mm, min(height, (10 + max(0, text_len - 1) * 0.35) * mm))
        table = Table([[content]], colWidths=[section_width], rowHeights=[compact_height], hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), .65, INK),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        return table


    def raddish_declaration_table(items, saved_data=None, signature_upload=None):
        saved_data = saved_data if isinstance(saved_data, dict) else {}
        values = {"signature": "", "date": "", "name": "", "nric": ""}
        # The Raddish application stores declaration inputs separately from
        # the labelled dynamic fields, under these exact HTML form keys.
        values["name"] = str(saved_data.get("declaration_name") or saved_data.get("appname") or "").strip()
        values["nric"] = str(saved_data.get("declaration_nric") or saved_data.get("appplace") or "").strip()
        values["date"] = str(saved_data.get("declaration_date") or "").strip()
        for label, answer, *_ in items:
            ln, val = norm(label), str(answer or "")
            if not val.strip() or val.strip() in {"—", "true", "false"}:
                continue
            if "signature" in ln:
                if not values["signature"]: values["signature"] = val
            elif "date" in ln:
                if not values["date"]: values["date"] = val
            elif "nric" in ln or "identity card" in ln:
                values["nric"] = val
            elif "name" in ln or "applicant" in ln:
                values["name"] = val
        signature_image = (
            _file_flowable(styles, signature_upload, max_width=42 * mm, max_height=15 * mm)
            if signature_upload else Paragraph("", styles["value"])
        )
        data = [
            [Paragraph("<b>Signature of applicant</b>", styles["value"]),
             Paragraph("<b>Date</b>", styles["value"])],
            [signature_image,
             Paragraph(raddish_safe(values["date"]), styles["value"])],
            [Paragraph(f'<b>Name:</b> {raddish_safe(values["name"])}', styles["value"]),
             Paragraph(f'<b>NRIC:</b> {raddish_safe(values["nric"])}', styles["value"])],
        ]
        table = Table(data, colWidths=[section_width * .65, section_width * .35],
                      rowHeights=[10*mm, 19*mm, 15*mm], hAlign="LEFT", splitByRow=1)
        table.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), .55, LINE),
            ("INNERGRID", (0, 0), (-1, -1), .4, LINE),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        return table

    def documents_block():
        # Supporting files are appended after the form as separate full-page attachments.
        return []
        doc_icon = _static_image("document-submission.png", 18 * mm, 18 * mm)
        doc_title = Paragraph("Documents Submission", styles["section"])
        doc_header = Table([[doc_icon, doc_title]] if doc_icon else [[doc_title]],
                           colWidths=[21 * mm, section_width - 21 * mm] if doc_icon else [section_width])
        doc_header.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), HEADER_BG), ("BOX", (0, 0), (-1, -1), 0.4, LINE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        block = [doc_header]
        uploaded_items = []
        for uploaded in app.files.all().order_by("uploaded_at", "id"):
            field_name = getattr(uploaded, "field_name", "") or "document"
            uploaded_items.append((_human_pdf_label(field_name), uploaded))
        block.append(_file_grid(styles, uploaded_items, columns=2, width=section_width, max_height=65 * mm) if uploaded_items else Paragraph("No files were uploaded with this application.", styles["muted"]))
        block.append(Spacer(1, 8))
        return block

    subtitles = {}
    if slug == "raddish":
        subtitles = {
            "Employment History": "Please give details here of full-time jobs. Start with your present or most recent position.",
            "Reference Details": "Please provide at least two",
        }
    if slug == "nevigate":
        subtitles = {
            "Education": "Please list in chronological order and attach copies of the relevant certificates.",
            "Computer / Software Skills": "Please indicate level of competency in computer usage.",
            "Awards": "Scholarships / Awards / Prizes / Special Recognition / Designations / Sports Achievements etc (Please attach relevant proof of qualifications to support your application)",
            "Employment History": "List employment history in chronological order (including industrial training, vacation work and part-time positions)",
            "References Details": "Give names of responsible persons, preferable for those in business or professional of which one referee must be Malaysian. Minimum period of acquaintance must be at least 3 years. Do not list relatives.",
            "Additional Information": "",
        }

    docs_insert_title = "Other Information" if slug == "raddish" else "Additional Information"
    docs_inserted = False
    # Nevigate keeps its own five-page grouping. Raddish follows the original
    # RTSB four-page section order and page boundaries only in the Raddish path.

    # Nevigate-specific original-form tables. These are deliberately isolated
    # from the Raddish branch so no other company's PDF layout is changed.
    def nevigate_text(item):
        value = item[1] if len(item) > 1 else ""
        if slug == "nevigate":
            if isinstance(value, (list, tuple, set)):
                value = next((part for part in reversed(list(value)) if str(part).strip()), "")
            if isinstance(value, bool):
                return "Yes" if value else ""
        text = str(value or "").strip()
        if text.casefold() in {"true", "option1", "1", "on"}:
            return "Yes"
        if text.casefold() in {"option2", "false"}:
            return "No"
        return "" if text.casefold() in {"—", "-", "none", "null", "false", "n/a", "please select"} else text

    def nevigate_grid(headers, rows, weights=None):
        weights = weights or [1] * len(headers)
        total = sum(weights)
        widths = [section_width * weight / total for weight in weights]
        nevigate_head = ParagraphStyle(
            "NevigateOriginalTableHead", parent=styles["value"],
            fontName="Helvetica-Bold", fontSize=8.2, leading=10,
            textColor=colors.black, alignment=TA_CENTER,
        )
        nevigate_body = ParagraphStyle(
            "NevigateOriginalTableBody", parent=styles["value"],
            fontSize=8.2, leading=10,
        )
        data = [[Paragraph(_escape(header), nevigate_head) for header in headers]]
        for row in rows:
            data.append([Paragraph(_escape(str(cell or "")), nevigate_body) for cell in row])
        table = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        commands = [
            ("BACKGROUND", (0, 0), (-1, -1), colors.white),
            ("TEXTCOLOR", (0, 0), (-1, -1), colors.black),
            ("BOX", (0, 0), (-1, -1), .55, colors.black),
            ("INNERGRID", (0, 0), (-1, -1), .35, colors.black),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]
        table.setStyle(TableStyle(commands))
        return table

    def nevigate_qa_table(items):
        rows = []
        for label, answer in items:
            value = str(answer or "").strip()
            rows.append([str(label), value])
        return nevigate_grid(["Particulars", "Candidate's Answer"], rows, [2.1, 3.9])

    def nevigate_education_table(items):
        """Render education questions in the same order and wording as the original form."""
        columns = {"from": [], "to": [], "institution": [], "qualification": [], "course": []}
        for label, answer in items:
            ln = norm(label)
            value = nevigate_text((label, answer))
            if not value:
                continue
            if any(x in ln for x in (
                "currently pursuing", "intend to pursue", "further education",
                "other courses", "course studying", "please give reasons",
                "please state", "please stated",
            )):
                continue
            if "month year from" in ln or re.search(r"\bfrom\b", ln):
                target = "from"
            elif "month year to" in ln or re.search(r"\bto\b", ln):
                target = "to"
            elif "highest qualification" in ln or "qualification" in ln:
                target = "qualification"
            elif "course studied" in ln or "course" in ln:
                target = "course"
            elif any(x in ln for x in ("school", "college", "university", "institution attended")):
                target = "institution"
            else:
                continue
            columns[target].append(value)

        count = max((len(v) for v in columns.values()), default=0)
        rows = []
        for i in range(count):
            row = [columns[c][i] if i < len(columns[c]) else ""
                   for c in ("from", "to", "institution", "qualification", "course")]
            if any(row):
                rows.append(row)

        def education_value(raw):
            if isinstance(raw, bool):
                return "Yes" if raw else "No"
            value = str(raw or "").strip()
            low = value.casefold()
            if low in {"true", "1", "on", "checked", "option1", "✓"}:
                return "Yes"
            if low in {"false", "0", "off", "option2"}:
                return "No"
            return nevigate_text(("education answer", value))

        def exact_education_value(key, yes_no=False):
            raw = fields.get(key, "")
            if isinstance(raw, (list, tuple)):
                raw = next((item for item in reversed(raw) if str(item).strip()), "")
            return education_value(raw) if yes_no else nevigate_text((key, raw))

        current_answer = exact_education_value("currently_pursuing", yes_no=True)
        current_details = exact_education_value("currently_pursuing_details")
        future_answer = exact_education_value("intend_to_pursue", yes_no=True)
        future_details = exact_education_value("intend_to_pursue_reasons")

        parts = [nevigate_grid(
            ["Month / Year From", "Month / Year To", "School, College, University Attended", "Highest Qualification", "Course Studied"],
            rows, [.75, .75, 2.5, 1.5, 1.25]
        )]
        question_rows = [
            ["Are you currently pursuing further education? Yes/No", current_answer],
            ["If yes, please stated course studying & university:", current_details],
            ["Do you intend to pursue other courses/qualifications in the future? Yes/No", future_answer],
            ["Please give reasons:", future_details],
        ]
        parts.extend([
            Spacer(1, 4),
            nevigate_grid(["Further Education", "Answer / Details"], question_rows, [2.7, 3.3])
        ])
        return parts

    def nevigate_repeat_records(items, section_index, columns):
        """Build stable Nevigate repeated rows from each saved field key and label."""
        records = {}
        seen = set()

        def record_key(key):
            match = re.search(r"(repeat\d+)_row(\d+)_", str(key), re.I)
            return (match.group(1).lower(), int(match.group(2))) if match else ("base", 0)

        def classify(label, key):
            # Prefer the actual Nevigate input name. Some saved _field_labels
            # entries are generic/reused, so label-first matching can map both
            # From and To to the same column.
            key_base = re.sub(r"^repeat\d+_row\d+_", "", str(key), flags=re.I)
            key_base = re.sub(r"__\d+$", "", key_base).casefold()
            key_base = re.sub(r"_\d+$", "", key_base)
            exact_suffixes = (
                ("from", ("_month_year_from", "_date_from", "_year_from", "_from")),
                ("to", ("_month_year_to", "_date_to", "_year_to", "_to")),
                ("particulars", ("_particulars",)),
                ("position", ("_position_held", "_membership_position")),
                ("title", ("_course_title", "_title_of_course")),
                ("college", ("_college_attended", "_institution_attended")),
                ("year", ("_year_of_qualification", "_qualification_year")),
            )
            for column, suffixes in exact_suffixes:
                if any(key_base.endswith(suffix) for suffix in suffixes):
                    if column in columns:
                        return column
            combined = norm(f"{label} {key}")
            for column, terms in columns.items():
                if any(term in combined for term in terms):
                    return column
            return None

        # Saved fields preserve DOM order, including all dynamically-added rows.
        for key, raw in fields.items():
            if str(key).startswith("_"):
                continue
            label = str(field_labels.get(key) or _human_pdf_label(key))
            key_base = re.sub(r"^repeat\d+_row\d+_", "", str(key), flags=re.I)
            key_base = re.sub(r"__\d+$", "", key_base).casefold()
            direct_prefixes = {
                3: ("technical_",), 4: ("membership_",), 9: ("employment_",)
            }.get(section_index, ())
            if not (direct_prefixes and key_base.startswith(direct_prefixes)):
                if section_for(label, key) != section_index:
                    continue
            value = nevigate_text((key, raw))
            if not value:
                continue
            column = classify(label, key)
            if not column:
                continue
            if column in {"from", "to"}:
                date_match = re.fullmatch(r"(\d{4})-(\d{2})-\d{2}", value)
                if date_match:
                    value = f"{date_match.group(2)}/{date_match.group(1)}"
                else:
                    # Date inputs may be saved as YYYY-MM or MM/YYYY.
                    month_match = re.fullmatch(r"(\d{4})-(\d{2})", value)
                    if month_match:
                        value = f"{month_match.group(2)}/{month_match.group(1)}"
            row_key = record_key(key)
            record = records.setdefault(row_key, {})
            if not record.get(column):
                record[column] = value
                seen.add((row_key, column))

        # Compatibility fallback for legacy submissions only when no labelled
        # fields could be mapped. Never mix repeat rows into the base record.
        if not records:
            for label, raw in items:
                value = nevigate_text((label, raw))
                if not value:
                    continue
                column = classify(label, "")
                if column:
                    records.setdefault(("base", 0), {})[column] = value

        ordered = sorted(records.items(), key=lambda item: (0 if item[0][0] == "base" else 1, item[0][1]))
        return [[record.get(column, "") for column in columns] for _, record in ordered if any(record.values())]

    def nevigate_family_table(items):
        relations = ("spouse", "father", "mother", "children", "siblings")
        headers = ["", "Name", "Age", "Previous / Present Occupation", "Contact Number"]
        rows = []
        for relation in relations:
            values = []
            for suffix in ("name", "age", "occupation", "contact"):
                raw = fields.get(f"{relation}_{suffix}", "")
                if isinstance(raw, (list, tuple)):
                    raw = next((item for item in reversed(raw) if str(item).strip()), "")
                values.append(nevigate_text((f"{relation}_{suffix}", raw)))
            if any(values):
                rows.append([relation.title()] + values)
        if not rows:
            return Paragraph("—", styles["muted"])
        return nevigate_grid(headers, rows, [0.85, 1.4, 0.55, 2.3, 1.1])

    def nevigate_technical_table(items):
        columns = {
            "from": ("month year from", "date from", "year from"),
            "to": ("month year to", "date to", "year to"),
            "title": ("title of course", "course title"),
            "college": ("college attended", "institution attended", "school attended"),
            "year": ("year of qualification", "qualification year"),
        }
        rows = nevigate_repeat_records(items, 3, columns)
        return nevigate_grid(
            ["Month / Year From", "Month / Year To", "Title of Course", "College Attended", "Year of Qualification"],
            rows, [.75, .75, 1.7, 2.0, 1.3]
        )

    def nevigate_membership_table(items):
        columns = {
            "particulars": ("particulars", "name of society", "name of professional body", "membership of"),
            "from": ("month year from", "date from", "year from"),
            "to": ("month year to", "date to", "year to"),
            "position": ("position held", "membership position"),
        }
        rows = nevigate_repeat_records(items, 4, columns)
        return nevigate_grid(
            ["Name of Society / Club / Association", "Month / Year From", "Month / Year To", "Position Held"],
            rows, [2.5, .75, .75, 1.35]
        )

    def nevigate_computer_table(items):
        skill_names = ("Microsoft Word", "Microsoft Excel", "Microsoft Power Point", "Microsoft Access", "Email / Internet")
        ratings = ("Good", "Moderate", "Poor")
        by_skill = {name: set() for name in skill_names}

        def record_skill(label, raw_value):
            label_norm = norm(label)
            if isinstance(raw_value, (list, tuple, set)):
                raw_value = next((item for item in reversed(list(raw_value)) if str(item).strip()), "")
            raw = str(raw_value or "").strip().casefold()
            if raw not in {"true", "1", "yes", "on", "option1", "checked", "✓"}:
                return
            skill_aliases = {
                "Microsoft Word": ("microsoft word", "word"),
                "Microsoft Excel": ("microsoft excel", "excel"),
                "Microsoft Power Point": ("microsoft power point", "powerpoint", "power point"),
                "Microsoft Access": ("microsoft access", "access"),
                "Email / Internet": ("email internet", "email", "internet"),
            }
            skill = next((name for name, aliases in skill_aliases.items()
                          if any(re.search(rf"\b{re.escape(alias)}\b", label_norm) for alias in aliases)), None)
            rating = next((level for level in ratings if re.search(rf"\b{level.lower()}\b", label_norm)), None)
            if skill and rating:
                by_skill[skill].add(rating)

        for key, raw in fields.items():
            record_skill(f"{field_labels.get(key, '')} {key}", raw)
        for label, raw in items:
            record_skill(label, raw)

        rows = [[name] + [("✓" if rating in by_skill[name] else "") for rating in ratings]
                for name in skill_names]
        parts = [nevigate_grid(["Software", "Good", "Moderate", "Poor"], rows, [2.5, 1, 1, 1])]

        # This textarea has one canonical Nevigate field name. Read only that
        # field from this application's own data; broad label matching can pull
        # similarly-labelled legacy/duplicate values into the PDF.
        software_raw = fields.get("software_experience", "")
        if isinstance(software_raw, (list, tuple)):
            software_raw = next((item for item in reversed(software_raw) if str(item).strip()), "")
        software_value = nevigate_text(("software_experience", software_raw))
        software_experience = [software_value] if software_value else []

        prompt = Paragraph(
            "Please stated your software experience: <i>(Especially for Audit/Tax/Secretarial)</i>",
            ParagraphStyle("NevigateSoftwareExperiencePrompt", parent=styles["value"],
                           fontName="Helvetica", fontSize=8, leading=10)
        )
        answer = Paragraph(
            "<br/>".join(_escape(value) for value in software_experience),
            ParagraphStyle("NevigateSoftwareExperienceAnswer", parent=styles["value"],
                           fontName="Helvetica", fontSize=8, leading=10)
        )
        experience_box = Table([[prompt], [answer]], colWidths=[section_width],
                               rowHeights=[None, 27 * mm], hAlign="LEFT")
        experience_box.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), .55, colors.black),
            ("LINEBELOW", (0, 0), (-1, 0), .35, colors.black),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, 0), 4),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
            ("TOPPADDING", (0, 1), (-1, 1), 5),
            ("BOTTOMPADDING", (0, 1), (-1, 1), 5),
        ]))
        parts.extend([Spacer(1, 3), experience_box])
        return parts

    def nevigate_awards_table(items):
        columns = {
            "year": ("year",),
            "description": ("title description basis for the awards", "description basis for awards", "award title", "award description"),
            "organization": ("organization country", "organization", "country"),
        }
        rows = nevigate_repeat_records(items, 8, columns)
        return nevigate_grid(
            ["Year", "Title / Description / Basis for Awards", "Organization / Country"],
            rows, [0.8, 2.8, 1.7]
        )

    def nevigate_employment_table(items, notice_items=None):
        """Render each Nevigate employment entry once, grouped by its repeat-row key."""
        records = {}

        def employment_row_key(key):
            match = re.search(r"(repeat\d+)_row(\d+)_", str(key), re.I)
            return (match.group(1).lower(), int(match.group(2))) if match else ("base", 0)

        for raw_key, raw_value in fields.items():
            if str(raw_key).startswith("_"):
                continue
            raw_label = str(field_labels.get(raw_key) or _human_pdf_label(raw_key))
            combined = norm(f"{raw_label} {raw_key}")
            if not any(term in norm(raw_label) for term in ("employment record", "employment history", "employer")):
                continue
            value = nevigate_text((raw_key, raw_value))
            if not value:
                continue

            column = None
            if any(term in combined for term in ("designation leaving", "leaving designation")) or "designation_leaving" in str(raw_key):
                column = "leaving"
            elif any(term in combined for term in ("designation joining", "joining designation")) or "designation_joining" in str(raw_key):
                column = "joining"
            elif "designation" in combined:
                column = "joining"
            elif any(term in combined for term in ("date from", "month year from", "employment date from")):
                column = "from"
            elif any(term in combined for term in ("date to", "month year to", "employment date to")):
                column = "to"
            elif any(term in combined for term in ("company name principal activities", "company name", "principal activities")):
                column = "company"
            elif "address" in combined:
                column = "address"
            elif any(term in combined for term in ("starting salary", "salary starting")):
                column = "starting"
            elif any(term in combined for term in ("last drawn salary", "salary last drawn")):
                column = "last"
            elif any(term in combined for term in ("reasons for leaving", "reason for leaving")):
                column = "reason"

            if column:
                row = records.setdefault(employment_row_key(raw_key), {})
                if not row.get(column):
                    row[column] = value

        # Compatibility fallback for legacy saved applications with no usable field labels.
        if not records:
            aliases = {
                "from": ("date from", "from date", "month year from"),
                "to": ("date to", "to date", "month year to"),
                "company": ("company name principal activities", "company name", "principal activities"),
                "address": ("company address", "employer address", "address"),
                "leaving": ("designation leaving", "leaving designation"),
                "joining": ("designation joining", "joining designation", "designation"),
                "starting": ("starting salary", "salary starting"),
                "last": ("last drawn salary", "salary last drawn"),
                "reason": ("reasons for leaving", "reason for leaving"),
            }
            for label, answer in items:
                ln = norm(label)
                value = nevigate_text((label, answer))
                if not value:
                    continue
                column = next((name for name, terms in aliases.items()
                               if any(term in ln for term in terms)), None)
                if column:
                    records.setdefault(("base", 0), {})[column] = value

        head = ParagraphStyle(
            "NevigateEmploymentHead", parent=styles["value"],
            fontName="Helvetica-Bold", fontSize=7.4, leading=8.5,
            textColor=colors.black, alignment=TA_CENTER,
        )
        body = ParagraphStyle(
            "NevigateEmploymentBody", parent=styles["value"],
            fontName="Helvetica", fontSize=7.6, leading=9,
            textColor=colors.black,
        )
        def cell(value, style=body):
            return Paragraph(_escape(value or "").replace("\\n", "<br/>"), style)

        data = [
            [cell("Month / Year", head), "", cell("Company Name & Address / Principal Activities", head),
             cell("Designation", head), cell("Monthly Salary", head), "", cell("Reason for Leaving", head)],
            [cell("From", head), cell("To", head), "", Paragraph("1. Joining<br/>2. Leaving", head),
             cell("Starting", head), cell("Last Drawn", head), ""],
        ]
        commands = [
            ("SPAN", (0, 0), (1, 0)), ("SPAN", (2, 0), (2, 1)),
            ("SPAN", (3, 0), (3, 1)), ("SPAN", (4, 0), (5, 0)),
            ("SPAN", (6, 0), (6, 1)), ("BOX", (0, 0), (-1, -1), .55, colors.black),
            ("INNERGRID", (0, 0), (-1, -1), .35, colors.black),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (0, 0), (-1, 1), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]

        ordered_records = sorted(records.items(), key=lambda item: (0 if item[0][0] == "base" else 1, item[0][1]))
        for _, record in ordered_records:
            if not any(record.values()):
                continue
            company_value = "\\n".join(x for x in (record.get("company", ""), record.get("address", "")) if x)
            row1 = len(data)
            data.append([
                cell(record.get("from", "")), cell(record.get("to", "")), cell(company_value),
                cell("1. Joining: " + record.get("joining", "") if record.get("joining") else "1. Joining"),
                cell(record.get("starting", "")), cell(record.get("last", "")), cell(record.get("reason", "")),
            ])
            row2 = len(data)
            data.append(["", "", "", cell("2. Leaving: " + record.get("leaving", "") if record.get("leaving") else "2. Leaving"), "", "", ""])
            for col in (0, 1, 2, 4, 5, 6):
                commands.append(("SPAN", (col, row1), (col, row2)))

        employment_grid = Table(
            data,
            colWidths=[section_width * .10, section_width * .10, section_width * .24,
                       section_width * .20, section_width * .12, section_width * .12,
                       section_width * .12],
            repeatRows=2, hAlign="LEFT"
        )
        employment_grid.setStyle(TableStyle(commands))

        notice_items = notice_items or []
        notice_map = {}
        for label, answer in notice_items:
            ln = norm(label)
            value = nevigate_text((label, answer))
            if "resignation notice period" in ln and value:
                notice_map["notice"] = value
            elif "earliest commencement date" in ln and value:
                notice_map["commencement"] = value
        notice_grid = nevigate_grid(
            ["Resignation Notice Period", "Earliest Commencement Date"],
            [[notice_map.get("notice", ""), notice_map.get("commencement", "")]], [1, 1]
        )
        return [employment_grid, Spacer(1, 4), notice_grid]

    def nevigate_references_table(items):
        """Read Nevigate referee values from their actual saved field keys first."""
        def saved_value(*keys):
            is_years = any(any(term in norm(key) for term in (
                "years", "year", "acquaintance", "acquainted", "known", "duration"
            )) for key in keys)
            if is_years:
                # Prefer an actual duration (e.g. 3, 5 years) over a selected
                # Yes/No option that older forms sometimes save in ref1years.
                for raw_key, raw_value in fields.items():
                    key_norm = norm(raw_key)
                    label_norm = norm(field_labels.get(raw_key, ""))
                    combined = f"{key_norm} {label_norm}"
                    if not any(term in combined for term in (
                        "years of acquaintance", "no of years", "years acquainted",
                        "period of acquaintance", "period acquainted", "years known",
                        "how long known", "duration of acquaintance",
                    )):
                        continue
                    value = nevigate_text((raw_key, raw_value))
                    if value and value.casefold() not in {"yes", "no"} and not re.fullmatch(
                        r"(?:true|false|option1|option2|on|off|1|0)", str(raw_value).strip(), re.I
                    ):
                        ref_match = re.search(r"(?:referee|reference|ref)\s*([12])\b|\bref([12])\b", combined)
                        requested_ref = next((re.search(r"ref(?:eree|erence)?\s*([12])", norm(k))
                                              for k in keys if re.search(r"ref(?:eree|erence)?\s*([12])", norm(k))), None)
                        if (
                            (not requested_ref and not ref_match)
                            or (
                                requested_ref and ref_match
                                and (ref_match.group(1) or ref_match.group(2)) == requested_ref.group(1)
                            )
                        ):
                            return value
            for key in keys:
                raw = fields.get(key)
                value = nevigate_text((key, raw))
                if value and not (is_years and value.casefold() in {"yes", "no"}):
                    return value
            # Different Nevigate form revisions generated slightly different
            # names for the same referee controls. Resolve the referee number
            # plus the meaning token rather than silently printing a dash.
            requested = [norm(key) for key in keys]
            ref_match = next((re.search(r"ref(?:eree|erence)?\s*([12])", k) for k in requested
                              if re.search(r"ref(?:eree|erence)?\s*([12])", k)), None)
            ref_no = ref_match.group(1) if ref_match else None
            semantic = (
                "years" if any(any(term in k for term in (
                    "years", "year", "acquaintance", "acquainted", "known"
                )) for k in requested)
                else "email" if any("email" in k for k in requested)
                else "phone" if any("phone" in k or "phn" in k for k in requested)
                else "occupation" if any("occupation" in k or "pos" in k for k in requested)
                else "company" if any("company" in k or "com" in k for k in requested)
                else "name"
            )
            aliases = {
                "years": ("year", "acquaintance", "acquainted", "known", "duration"),
                "email": ("email", "e mail"),
                "phone": ("phone", "telephone", "mobile", "contact"),
                "occupation": ("occupation", "position", "designation"),
                "company": ("company", "organisation", "organization"),
                "name": ("referee name", "reference name", "name"),
            }[semantic]
            for raw_key, raw_value in fields.items():
                key_norm = norm(raw_key)
                label_norm = norm(field_labels.get(raw_key, ""))
                combined = key_norm + " " + label_norm
                if ref_no and not re.search(rf"(?:ref|referee|reference)\s*{ref_no}\b|ref{ref_no}\b", combined):
                    continue
                if not ref_no and not any(t in combined for t in ("referee", "reference", "ref")):
                    continue
                if any(alias in combined for alias in aliases):
                    value = nevigate_text((raw_key, raw_value))
                    if value and not (semantic == "years" and value.casefold() in {"yes", "no"}):
                        return value
            return ""

        # These are the form's saved field names. Keep email and phone together
        # in the single Contact No. cell, as requested.
        fields_by_ref = [
            {
                "name": saved_value("ref1name", "referee1name", "reference1name"),
                "occupation": saved_value("ref1pos", "ref1occupation", "referee1occupation"),
                "company": saved_value("ref1com", "ref1company", "referee1company"),
                "email": saved_value("ref1email", "referee1email"),
                "phone": saved_value("ref1phn", "ref1phone", "referee1phone"),
                "years": saved_value("ref1years", "ref1acquaintance", "ref1year",
                                      "ref1_no_of_years_of_acquaintance", "years_of_acquaintance_1"),
            },
            {
                "name": saved_value("ref2name", "referee2name", "reference2name"),
                "occupation": saved_value("ref2pos", "ref2occupation", "referee2occupation"),
                "company": saved_value("ref2com", "ref2company", "referee2company"),
                "email": saved_value("ref2email", "referee2email"),
                "phone": saved_value("ref2phn", "ref2phone", "referee2phone"),
                "years": saved_value("ref2years", "ref2acquaintance", "ref2year",
                                      "ref2_no_of_years_of_acquaintance", "years_of_acquaintance_2"),
            },
        ]

        # Label-based fallback for installations whose saved fields use
        # generated names instead of ref1name/ref2name.
        aliases = (
            ("company", ("company name", "name of company", "company")),
            ("occupation", ("occupation", "position")),
            ("email", ("email address", "email", "e mail")),
            ("phone", ("phone number", "telephone number", "contact number", "phone", "telephone")),
            ("years", (
                "no of years of acquaintance", "years of acquaintance",
                "no of years acquainted", "years acquainted",
                "period of acquaintance", "period acquainted", "years known",
                "how many years", "duration of acquaintance",
            )),
            ("name", ("name of referee", "referee name", "reference name", "name")),
        )
        for label, raw in items:
            ln = norm(label)
            match = re.search(r"(?:reference|referee|ref)\s*([12])", ln)
            if not match:
                continue
            ref_idx = int(match.group(1)) - 1
            for candidate, names in aliases:
                if any(alias in ln for alias in names):
                    if candidate == "name" and any(x in ln for x in ("company name", "name of company")):
                        continue
                    value = nevigate_text((label, raw))
                    if candidate == "years" and value.casefold() in {"yes", "no"}:
                        continue
                    if value and not fields_by_ref[ref_idx][candidate]:
                        fields_by_ref[ref_idx][candidate] = value
                    break

        # Nevigate's current online form can save "No. of Years of Acquaintance"
        # as a generated field_* key without a Referee 1/2 prefix. Recover those
        # values from the source labels and assign them to referee rows in DOM order.
        unnumbered_years = []
        for raw_key, raw_value in fields.items():
            label_text = str(field_labels.get(raw_key, "") or "")
            combined = norm(f"{raw_key} {label_text}")
            if any(term in combined for term in (
                "no of years of acquaintance", "years of acquaintance",
                "no of years acquainted", "years acquainted",
                "period of acquaintance", "period acquainted", "how long known",
                "years known", "how many years", "duration of acquaintance",
            )):
                value = nevigate_text((raw_key, raw_value))
                if value and value.casefold() not in {"yes", "no"} and str(raw_value).strip().casefold() not in {"true", "false", "option1", "option2", "on", "off", "1", "0", "checked", "selected"}:
                    ref_match = re.search(r"(?:referee|reference|ref)\s*([12])", combined)
                    if ref_match:
                        idx = int(ref_match.group(1)) - 1
                        if not fields_by_ref[idx]["years"]:
                            fields_by_ref[idx]["years"] = value
                    else:
                        unnumbered_years.append(value)
        for idx, value in enumerate(unnumbered_years[:2]):
            if not fields_by_ref[idx]["years"]:
                fields_by_ref[idx]["years"] = value

        # Also accept an unnumbered label from the grouped section rows.
        for label, raw_value in items:
            label_norm = norm(label)
            if any(term in label_norm for term in (
                "no of years of acquaintance", "years of acquaintance",
                "period of acquaintance", "how long known", "years known",
            )):
                value = nevigate_text((label, raw_value))
                if value and value.casefold() not in {"yes", "no"} and not any(record["years"] == value for record in fields_by_ref):
                    target = next((record for record in fields_by_ref if not record["years"]), None)
                    if target:
                        target["years"] = value

        # If labels have no reference number, use the ordered field groups only
        # as a last resort; do not overwrite any direct saved-key value.
        if not any(any(record.values()) for record in fields_by_ref):
            vals = [(norm(label), nevigate_text((label, raw))) for label, raw in items]
            vals = [(label, value) for label, value in vals if value and label not in {"reference 1", "reference 2", "referee 1", "referee 2"}]
            order = ("name", "occupation", "company", "email", "phone", "years")
            for i, (_, value) in enumerate(vals[:12]):
                fields_by_ref[i // 6][order[i % 6]] = value

        # Final fallback for versions that save the control as a generated
        # field_* key and label it "No. of Years Acquainted" (without a
        # Referee 1/2 prefix). Keep the original field order for those values.
        year_candidates = []
        year_terms = (
            "years of acquaintance", "no of years of acquaintance",
            "years acquainted", "no of years acquainted",
            "period of acquaintance", "period acquainted", "years known",
            "how long known", "how many years", "duration of acquaintance",
        )
        for raw_key, raw_value in fields.items():
            raw_label = str(field_labels.get(raw_key, "") or "")
            combined = norm(f"{raw_key} {raw_label}")
            if not any(term in combined for term in year_terms):
                continue
            value = nevigate_text((raw_key, raw_value))
            if not value or value.casefold() in {"yes", "no"}:
                continue
            ref_match = re.search(r"(?:referee|reference|ref)\s*([12])\b|\bref([12])\b", combined)
            if ref_match:
                ref_no = int(ref_match.group(1) or ref_match.group(2)) - 1
                if not fields_by_ref[ref_no]["years"]:
                    fields_by_ref[ref_no]["years"] = value
            elif value not in year_candidates:
                year_candidates.append(value)
        for ref_no, value in enumerate(year_candidates[:2]):
            if not fields_by_ref[ref_no]["years"]:
                fields_by_ref[ref_no]["years"] = value

        rows = []
        for rec in fields_by_ref:
            if any(rec.values()):
                contact = " / ".join(x for x in (rec["phone"], rec["email"]) if x)
                rows.append([rec["name"], rec["occupation"], rec["company"], contact, rec["years"]])
        return [nevigate_grid(
            ["Name", "Occupation", "Company Name", "Contact No. / Email Address", "No. of Years of Acquaintance"],
            rows, [1.2, 1.2, 1.5, 1.8, 1.2]
        ), Paragraph("By providing the details of your referees above, We assume You have given us permission to contact them. To Protect Your Confidentiality,we will only contact your present employer when you have taken up our offer.", styles["muted"])]

    def nevigate_additional_table(items):
        """Keep the original numbered prompts and map saved Yes/No ticks in DOM order."""
        prompts = [
            "1. Remuneration / Salary expected",
            "2. Career goals",
            "3. Names of friends or relatives working in this Company",
            "4. Other useful information to support your application",
            "5. Do you have your own transport? Yes / No",
            "6. Are you willing to travel outstation or being allocated? Yes / No",
            "7. Have you have any criminal record and or bankruptcy action? Yes / No",
            "8. Have you ever been issued warning letter, suspended & dismissed from work? Yes / No",
            "9. Are you currently undergoing long term medical treatment? Yes / No",
        ]
        rows = []
        used = set()
        # Four free-response fields are identified by their actual source labels.
        free_terms = [
            ("remuneration", "salary expected"),
            ("career goals", "career goal"),
            ("friends or relatives", "working in this company", "friend", "relative"),
            ("other useful information",),
        ]
        for prompt, terms in zip(prompts[:4], free_terms):
            answer = ""
            # Search the full saved payload first: some versions put the visible
            # question in _field_labels while the section grouping label is generic.
            for raw_key, raw_value in fields.items():
                if str(raw_key).startswith("_"):
                    continue
                combined = norm(f"{raw_key} {field_labels.get(raw_key, '')}")
                if any(term in combined for term in terms):
                    candidate = nevigate_text((raw_key, raw_value))
                    if candidate:
                        answer = candidate
                        break
            if not answer:
                for index, (label, raw_value) in enumerate(items):
                    if index in used:
                        continue
                    ln = norm(label)
                    if any(term in ln for term in terms):
                        answer = nevigate_text((label, raw_value))
                        used.add(index)
                        break
            rows.append([prompt, answer])

        # The source HTML stores the Yes/No checkboxes as option1/option2 and
        # labels them only "Yes" or "No". Preserve the selected option order
        # (the same order as the five original questions).
        yes_no = []
        for index, (label, raw_value) in enumerate(items):
            if norm(label) in {"yes", "no"}:
                yes_no.append((index, nevigate_text((label, raw_value))))
        detail_terms = [
            ("type car motorcycle",),
            ("if no please give reasons",),
            ("if yes please give reasons",),
            ("if yes please give reasons",),
            ("if yes please give the detail", "if yes please give detail"),
        ]
        def selected_yes_no(raw_value):
            if isinstance(raw_value, bool):
                return "Yes" if raw_value else "No"
            raw = str(raw_value or "").strip().casefold()
            if raw in {"yes", "true", "1", "on", "checked", "option1", "✓"}:
                return "Yes"
            if raw in {"no", "false", "0", "off", "option2"}:
                return "No"
            return ""

        question_terms = [
            ("own transport", "possess own transport", "do you have your own transport"),
            ("willing to travel", "travel outstation", "outstation", "being allocated"),
            ("criminal record", "bankruptcy action", "bankruptcy"),
            ("warning letter", "suspended", "dismissed from work"),
            ("long term medical treatment", "medical treatment"),
        ]
        for question_index in range(5):
            answer = ""
            for raw_key, raw_value in fields.items():
                if str(raw_key).startswith("_"):
                    continue
                combined = norm(f"{raw_key} {field_labels.get(raw_key, '')}")
                if any(term in combined for term in question_terms[question_index]):
                    answer = selected_yes_no(raw_value) or nevigate_text((raw_key, raw_value))
                    if answer:
                        break
            # Older versions store the selected option only as a generated
            # "Field No 5"/"Field Yes 66" field. Use it for own transport
            # before considering the generic ordered Yes/No labels.
            if not answer and question_index == 0:
                for raw_key, raw_value in fields.items():
                    raw_label = norm(f"{raw_key} {field_labels.get(raw_key, '')}")
                    if re.search(r"field (?:yes|no) \d+", raw_label):
                        answer = selected_yes_no(raw_value)
                        if answer:
                            break
            if not answer and question_index < len(yes_no):
                answer = yes_no[question_index][1]
                used.add(yes_no[question_index][0])
            detail_terms_for_question = detail_terms[question_index]
            for index, (label, raw_value) in enumerate(items):
                if index in used:
                    continue
                ln = norm(label)
                if any(term in ln for term in detail_terms_for_question):
                    detail = nevigate_text((label, raw_value))
                    if detail:
                        answer = " / ".join(x for x in (answer, detail) if x)
                    used.add(index)
                    break
            rows.append([prompts[4 + question_index], answer])

        # Question 6 is sometimes saved as a standalone option1/option2
        # field, with the question text present only in _field_labels. Resolve
        # that answer directly so it cannot be lost or shifted by other Yes/No
        # checkboxes in the Additional Information section.
        travel_answer = ""
        for raw_key, raw_value in fields.items():
            saved_label = str(field_labels.get(raw_key, "") or "")
            combined = norm(f"{raw_key} {saved_label}")
            if any(term in combined for term in (
                "willing to travel", "travel outstation", "outstation",
                "being allocated", "allocated travel",
            )):
                travel_answer = selected_yes_no(raw_value)
                if travel_answer:
                    break
                # Some records store the selected answer as plain text.
                candidate = nevigate_text((raw_key, raw_value))
                if candidate.casefold() in {"yes", "no"}:
                    travel_answer = candidate.title()
                    break
        if not travel_answer:
            for label, raw_value in items:
                if any(term in norm(label) for term in (
                    "willing to travel", "travel outstation", "outstation",
                    "being allocated", "allocated travel",
                )):
                    candidate = nevigate_text((label, raw_value))
                    if candidate.casefold() in {"yes", "no"}:
                        travel_answer = candidate.title()
                        break
        if travel_answer and len(rows) >= 6:
            rows[5][1] = travel_answer

        # Retain any other submitted value (including older saved fields with
        # nonstandard labels) rather than silently dropping candidate data.
        # Do not append orphaned Yes/No option values (these create the stray
        # standalone Yes / Yes row beneath question 9 in some saved forms).
        for index, (label, raw_value) in enumerate(items):
            if index in used or norm(label) in {"yes", "no"}:
                continue
            value = nevigate_text((label, raw_value))
            label_norm = norm(label)
            if re.fullmatch(r"field (?:yes|no) ?\d+", label_norm):
                continue
            if value and not any(token in label_norm for token in ("signature", "upload", "image", "photograph", "photo")):
                rows.append([str(label), value])
        return nevigate_grid(["Additional Information", "Candidate's Answer"], rows, [2.3, 3.7])


    def nevigate_consent_table(items):
        rows = []
        for label, answer in items:
            value = nevigate_text((label, answer))
            if value:
                rows.append([label, value])
        return nevigate_grid(["PDPA Consent Details", "Candidate's Answer"], rows, [2.2, 3.8])

    for idx, (title, icon) in enumerate(sections):
        if slug == "nevigate" and title == "Notice Period":
            continue
        # Raddish sections flow continuously. Do not force these sections to a
        # new page because that creates unnecessary white space and an uneven
        # page composition. ReportLab will move them when the current page is full.
        # Nevigate content flows continuously so each page uses its available
        # height instead of leaving large gaps caused by fixed section breaks.
        # Raddish sections flow continuously across pages. Avoid forced page
        # breaks so short sections do not leave large unused areas at the
        # bottom of a page.
        if title == docs_insert_title and not docs_inserted:
            story.extend(documents_block())
            docs_inserted = True

        raddish_table_titles = {
            "Family Information (Parents, Brothers. Sisters, Spouse, Children)",
            "Education",
            "Other Academic or Professional Qualifications (Including training courses attended)",
            "Professional Memberships (Technical, Professional or Occupation Training etc...)",
            "Language Proficiency",
            "Employment History",
            "Reference Details",
            "Additional Information",
            "Other Information",
            "Applicant Declaration",
        }
        if not (slug == "raddish" and title in raddish_table_titles) and not (
            slug == "nevigate" and title in {
                "Personal Information", "Applicant Declaration",
                "Nevigate Personal Data Consent for Job Applicants",
            }
        ):
            display_title = title
            if slug == "raddish" and title == "Personal Information":
                display_title = "Personal Details"
            if slug == "nevigate":
                display_title = {
                    "Family Information (Parents, Brothers. Sisters, Spouse, Children)": "FAMILY PARTICULARS",
                    "Education": "EDUCATIONAL BACKGROUND",
                    "Technical / Professional Qualification": "TECHNICAL / PROFESSIONAL QUALIFICATION",
                    "Membership of Professional Bodies, Societies, Clubs, Associations, Resident's and Other Committees.": "MEMBERSHIP OF PROFESSIONAL BODIES, SOCIETIES, CLUBS, ASSOCIATIONS, RESIDENTS’ AND OTHER COMMITTEES",
                    "Activities / Interest / Hobbies": "HOBBIES & INTERESTS",
                    "Language / Dialects": "LANGUAGES / DIALECTS",
                    "Computer / Software Skills": "COMPUTER / SOFTWARE SKILLS",
                    "Awards": "AWARDS",
                    "Employment History": "EMPLOYMENT RECORD",
                    "Notice Period": "RESIGNATION NOTICE PERIOD",
                    "References Details": "REFEREES",
                    "Additional Information": "ADDITIONAL INFORMATION / DECLARATION",
                }.get(title, title)
            story.append(section_header(display_title, icon, subtitles.get(title)))
        if slug == "raddish" and title == "Personal Information":
            section_content = raddish_personal_table(grouped[idx])
        elif title == "Family Information (Parents, Brothers. Sisters, Spouse, Children)":
            section_content = (raddish_family_matrix(grouped[idx]) if slug == "raddish"
                               else nevigate_family_table(grouped[idx]))
        elif slug == "raddish" and title == "Education":
            section_content = raddish_education_table(grouped[idx])
        elif slug == "raddish" and title.startswith("Other Academic or Professional Qualifications"):
            academic_rows = {}
            academic_fields = {
                "professional_qualification_1": "particulars",
                "professional_qualification_year_from_1": "from",
                "professional_qualification_year_to_1": "to",
            }
            for label, answer, *extra in grouped[idx]:
                key = str(extra[0] or "") if extra else ""
                compact = re.sub(r"^repeat\d+_row\d+_", "", key, flags=re.I)
                compact = re.sub(r"__\d+$", "", compact)
                target = academic_fields.get(compact.casefold())
                if not target:
                    ln = norm(label)
                    target = ("particulars" if "particular" in ln else
                              "from" if "date from" in ln or "year from" in ln else
                              "to" if "date to" in ln or "year to" in ln else None)
                value = str(answer or "").strip()
                if not target or not value or value in {"—", "-", "true", "false"}:
                    continue
                row_key = raddish_repeat_record_key(key)
                academic_rows.setdefault(row_key, {"particulars": "", "from": "", "to": ""})[target] = value
            rows = [[rec["particulars"], rec["from"], rec["to"]]
                    for _, rec in sorted(academic_rows.items(), key=lambda item: (item[0][0], item[0][1]))]
            while len(rows) < 2:
                rows.append(["", "", ""])
            section_content = raddish_grid(["Particulars", "From", "To"], rows, [0.54, 0.23, 0.23])
        elif slug == "raddish" and title.startswith("Professional Memberships"):
            section_content = raddish_form_table(grouped[idx], ["Name of Professional Body", "Membership Position", "Date Admitted"], [0.40, 0.34, 0.26])
        elif slug == "raddish" and title == "Employment History":
            # Raddish.html has one original employment card and an Add More
            # button. Its JS names cloned controls repeatN_rowM_<fieldname>.
            # Older saved submissions can also have a __N duplicate suffix.
            employment_fields = (
                "employment_date_from_1", "employment_date_to_1",
                "employer_name_1", "employer_address_1", "employer_business_1",
                "employment_work_1", "last_drawn_salary_1", "reason_for_leaving_1",
            )

            def raddish_value_text(value):
                if value is None or isinstance(value, (bool, dict)):
                    return ""
                if isinstance(value, (list, tuple)):
                    return "\n".join(filter(None, (raddish_value_text(item) for item in value)))
                text = str(value).strip()
                return "" if text.casefold() in {"", "none", "null", "true", "false", "—", "-", "n/a", "select", "please select"} else text

            field_pattern = "|".join(re.escape(name) for name in employment_fields)
            saved_key_pattern = re.compile(
                r"(?P<field>" + field_pattern + r")(?:__\d+)?$",
                re.IGNORECASE,
            )
            repeat_pattern = re.compile(r"(?P<group>repeat\d+)_row(?P<row>\d+)_", re.IGNORECASE)
            # The form's saved names can contain a repeat-group prefix, and
            # duplicate-control suffixes may be appended. Match the employment
            # field token at the end instead of requiring one exact full key.
            employment_records = {}
            for saved_key, saved_value in fields.items():
                key_text = str(saved_key or "").strip()
                match = saved_key_pattern.search(key_text)
                if not match:
                    continue
                value = raddish_value_text(saved_value)
                if not value:
                    continue
                repeat_match = repeat_pattern.search(key_text)
                group_name = repeat_match.group("group").lower() if repeat_match else "base"
                row_number = int(repeat_match.group("row")) if repeat_match else 0
                field_name = match.group("field").lower()
                employment_records.setdefault((group_name, row_number), {})[field_name] = value

            # Some saved Raddish submissions use shorter/older input names
            # (for example from_1, employer_1, job_title_1). Resolve those
            # aliases from both the saved key and its stored field label.
            employment_aliases = {
                "employer_name_1": ("employer name", "company name", "name of employer"),
                "employer_address_1": ("employer address", "company address", "business address"),
                "employer_business_1": ("nature of business", "business nature", "type of business"),
                "employment_work_1": ("job title", "job designation", "nature of work",
                                      "accountabilities", "responsibilities", "position held"),
                "last_drawn_salary_1": ("last drawn salary", "salary drawn", "last salary"),
                "reason_for_leaving_1": ("reason for leaving", "reasons for leaving"),
            }
            for saved_key, saved_value in fields.items():
                key_text = str(saved_key or "")
                value = raddish_value_text(saved_value)
                if not value:
                    continue
                label_text = str(field_labels.get(saved_key) or "")
                haystack = norm(f"{key_text} {label_text}")
                target = next((field for field, aliases in employment_aliases.items()
                               if any(re.search(rf"\b{re.escape(norm(alias))}\b", haystack)
                                      for alias in aliases)), None)
                # "Year From/To" and "Date From/To" labels also occur in
                # other Raddish sections. Accept legacy date aliases only when
                # the saved key itself identifies employment history.
                key_context = norm(key_text)
                has_employment_context = any(token in key_context for token in (
                    "employment", "employer", "work_history", "job_history",
                    "employment_history", "experience"
                ))
                if not target and has_employment_context:
                    if re.search(r"\b(date from|from date|start date|employment from)\b", haystack):
                        target = "employment_date_from_1"
                    elif re.search(r"\b(date to|to date|end date|employment to)\b", haystack):
                        target = "employment_date_to_1"
                if not target and re.search(r"\bemployer\b", haystack) and not any(
                    token in haystack for token in ("address", "business", "nature")
                ):
                    target = "employer_name_1"
                if not target:
                    continue
                repeat_match = repeat_pattern.search(key_text)
                group_name = repeat_match.group("group").lower() if repeat_match else "base"
                row_number = int(repeat_match.group("row")) if repeat_match else 0
                employment_records.setdefault((group_name, row_number), {}).setdefault(target, value)

            employment_table_rows = []
            for record_key in sorted(employment_records, key=lambda item: (item[0], item[1])):
                record = employment_records[record_key]
                employer_parts = [record.get(name, "") for name in (
                    "employer_name_1", "employer_address_1", "employer_business_1"
                )]
                values = [
                    record.get("employment_date_from_1", ""),
                    record.get("employment_date_to_1", ""),
                    "\n".join(part for part in employer_parts if part),
                    record.get("employment_work_1", ""),
                    record.get("last_drawn_salary_1", ""),
                    record.get("reason_for_leaving_1", ""),
                ]
                if any(values):
                    employment_table_rows.append(values)

            section_content = raddish_grid(
                ["From", "To", "Name of Employer, Address, Nature of Business",
                 "Job Titles, Nature of Work, Accountabilities", "Last Drawn Salary", "Reasons for Leaving"],
                employment_table_rows, [.12, .12, .22, .22, .14, .14])
        elif slug == "raddish" and title == "Reference Details":
            # The Raddish form uses these exact candidate input names. Read
            # them directly from this application's saved section only.
            def ref_text(key):
                return raddish_value_text(fields.get(key))

            reference_rows = []
            for number, phone_key in ((1, "ref1phn"), (2, "ref2phone")):
                name = ref_text(f"ref{number}name")
                job_title = ref_text(f"ref{number}pos")
                employer = ref_text(f"ref{number}com")
                email = ref_text(f"ref{number}email")
                phone = ref_text(phone_key)
                relationship = ref_text(f"ref{number}relationship")
                row = [
                    name,
                    "\n".join(value for value in (job_title, employer) if value),
                    "\n".join(value for value in (phone, email) if value),
                    relationship,
                ]
                if any(row):
                    reference_rows.append(row)

            section_content = raddish_grid(
                ["Name", "Job Title & Employer", "Telephone No & Email Address", "Relationship"],
                reference_rows, [.24, .29, .29, .18])

        elif slug == "raddish" and title == "Briefly Describe Your Current / Most Recent Job Role & Responsibilities":
            section_content = raddish_writing_box(grouped[idx], height=48*mm)
        elif slug == "raddish" and title == "Leisure Activities":
            # Match the exact saved field used by the source HTML first.
            # The template calls this "please enter your leisure acivities"
            # (including its original spelling); older records may use a
            # shorter leisure/hobbies key. Do not alter the card image.
            leisure_items = []
            direct_leisure = fields.get("leisure_activities")
            if isinstance(direct_leisure, (list, tuple)):
                direct_leisure = ", ".join(str(value) for value in direct_leisure if str(value).strip())
            if str(direct_leisure or "").strip() and str(direct_leisure).strip().casefold() not in {"—", "-", "true", "false", "none", "null"}:
                leisure_items.append(("Leisure Activities", str(direct_leisure).strip(), "leisure_activities", "Leisure Activities"))
            for key, raw_value in fields.items():
                if leisure_items:
                    break
                if str(key).startswith("_") or raw_value in (None, "", False):
                    continue
                saved_label = str(field_labels.get(key) or "")
                key_label = norm(f"{saved_label} {key}")
                if ("please enter your leisure acivities" in key_label
                        or "leisure acivities" in key_label
                        or "leisure activities" in key_label
                        or "hobbies" in key_label):
                    if isinstance(raw_value, (list, tuple)):
                        raw_value = ", ".join(str(x) for x in raw_value if str(x).strip())
                    candidate = str(raw_value or "").strip()
                    if candidate.casefold() not in {"", "—", "-", "true", "false", "none", "null"}:
                        leisure_items.append(("Leisure Activities", candidate, key, saved_label))
                        break
            if not leisure_items:
                leisure_items = list(grouped[idx])
            section_content = raddish_writing_box(leisure_items, height=70*mm)
        elif slug == "raddish" and title == "Additional Information":
            section_content = raddish_writing_box(grouped[idx], prompt="Please state any relevant information which will support your application", height=70*mm)
        elif slug == "raddish" and title == "Other Information":
            questions = [
                ("What do you know about Raddish Technology S/B?", ("what do you know about raddish", "what do you know")),
                ("Have you any friends or relatives with Raddish Technology S/B? If yes, state name, designation and dept.", ("friends or relatives", "relatives with raddish")),
                ("Have you at any time been convicted or found guilty of any serious offence by any court? If yes, state offence or reasons.", ("convicted or found guilty", "serious offence", "convicted")),
                ("Have you ever been dismissed from any employment? If yes, state reasons.", ("dismissed from any employment", "ever been dismissed", "dismissed")),
                ("Have you any serious illness? If yes, indicate nature of illness.", ("serious illness", "nature of illness")),
                ("If you are successful for this position, when are you able to start?", ("when are you able to start", "successful for this position")),
                ("If you are successful appointed, what is your expected salary?", ("expected salary", "successful appointed")),
            ]
            # Use the actual question labels from the saved form. Only use
            # positional mapping for legacy records with no recognizable
            # question labels; retain empty positions so answers never shift.
            other_entries = []
            for key, raw_value in fields.items():
                if str(key).startswith("_"):
                    continue
                saved_label = str(field_labels.get(key) or _human_pdf_label(key))
                label_norm = norm(saved_label)
                key_norm = norm(key)
                if "other information" not in label_norm and not any(
                    token in label_norm or token in key_norm
                    for token in ("what do you know", "friends or relatives", "convicted", "dismissed", "serious illness", "when are you able to start", "expected salary")
                ):
                    continue
                if isinstance(raw_value, (list, tuple)):
                    raw_value = ", ".join(str(x) for x in raw_value if str(x).strip())
                other_entries.append((norm(f"{saved_label} {key}"), str(raw_value or "").strip()))

            has_question_labels = any(any(alias in label for alias in aliases)
                                      for label, _ in other_entries for _, aliases in questions)
            positional = list(grouped[idx])
            qrows = []
            for qindex, (question, aliases) in enumerate(questions):
                answer = ""
                for haystack, raw_value in other_entries:
                    if any(alias in haystack for alias in aliases):
                        candidate = raw_value.strip()
                        if candidate.casefold() not in {"", "—", "-", "true", "false", "none", "null"}:
                            answer = candidate
                            break
                if not has_question_labels and qindex < len(positional):
                    candidate = str(positional[qindex][1] or "").strip()
                    if candidate.casefold() not in {"", "—", "-", "true", "false", "none", "null"}:
                        answer = candidate
                qrows.append([Paragraph(
                    f'<b>{raddish_safe(question)}</b><br/><br/>{raddish_safe(answer)}',
                    styles["value"])])
            qtable = Table(qrows, colWidths=[section_width], hAlign="LEFT", splitByRow=1)
            qtable.setStyle(TableStyle([
                ("BOX", (0, 0), (-1, -1), .55, LINE), ("INNERGRID", (0, 0), (-1, -1), .4, LINE),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]))
            section_content = qtable
        elif slug == "raddish" and title == "Applicant Declaration":
            saved_declaration_data = ctx.get("form_saved_data") or fields
            declaration_files = ctx.get("files_by_field") or {}
            declaration_signature = _first_file(
                declaration_files, "applicant_signature", "signature_of_applicant",
                "declaration_signature",
            )
            if not declaration_signature:
                declaration_signature = next((
                    uploaded for key, uploaded in declaration_files.items()
                    if "applicant" in str(key).casefold()
                    and "signature" in str(key).casefold() and uploaded
                ), None)
            section_content = raddish_declaration_table(
                grouped[idx], saved_declaration_data, declaration_signature
            )
        elif slug == "nevigate" and title == "Language / Dialects":
            section_content = nevigate_language_matrix()
        elif slug == "raddish" and title == "Language Proficiency":
            section_content = raddish_language_matrix(grouped[idx])
        elif slug == "nevigate" and title == "Personal Information":
            # Match the original two-column Personal Particulars grid.
            personal = [(str(label), nevigate_text((label, answer))) for label, answer in grouped[idx]]
            def pick_personal(*needles, exclude=()):
                for label, value in personal:
                    ln = norm(label)
                    if value and any(n in ln for n in needles) and not any(x in ln for x in exclude):
                        return value
                return ""
            def personal_cell(label, value):
                return Paragraph(
                    f'<b>{_escape(label)}:</b> {_escape(value or "")}',
                    ParagraphStyle("NevigatePersonalCell", parent=styles["value"], fontName="Helvetica", fontSize=7.5, leading=9)
                )
            rows = [
                [personal_cell("Name as in NRIC", pick_personal("name as in nric", "full name", "applicant name")), ""],
                [personal_cell("Identity Card No", pick_personal("identity card", "identity card no", "nric", exclude=("name as in",))), personal_cell("Passport No (Applicable to Non-Malaysian Applicant)", pick_personal("passport"))],
                [personal_cell("Residence Address", pick_personal("residence address", "residential address", exclude=("email", "e-mail"))), ""],
                [personal_cell("Date of Birth", pick_personal("date of birth", "dob")), personal_cell("Mobile No.", pick_personal("mobile"))],
                [personal_cell("Place of Birth", pick_personal("place of birth")), personal_cell("Residence Contact No", pick_personal("residence contact", "home telephone", "telephone"))],
                [personal_cell("Race", pick_personal("race")), personal_cell("E-mail Address", pick_personal("email", "e mail"))],
                [personal_cell("Religion", pick_personal("religion")), personal_cell("E.P.F No", pick_personal("epf"))],
                [personal_cell("Gender", pick_personal("gender")), personal_cell("Income Tax No", pick_personal("income tax"))],
                [personal_cell("Marital Status", pick_personal("marital status")), personal_cell("SOCSO No", pick_personal("socso"))],
                [personal_cell("Height (cm)", pick_personal("height")), personal_cell("Weight (kg)", pick_personal("weight"))],
            ]
            section_content = Table(rows, colWidths=[section_width * .5, section_width * .5], hAlign="LEFT",
                                    splitByRow=1)
            section_content.setStyle(TableStyle([
                ("SPAN", (0, 0), (1, 0)), ("SPAN", (0, 2), (1, 2)),
                ("BOX", (0, 0), (-1, -1), .55, colors.black),
                ("INNERGRID", (0, 0), (-1, -1), .35, colors.black),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]))
        elif slug == "nevigate" and title.startswith("Family Information"):
            section_content = nevigate_family_table(grouped[idx])
        elif slug == "nevigate" and title == "Education":
            section_content = nevigate_education_table(grouped[idx])
        elif slug == "nevigate" and title == "Technical / Professional Qualification":
            section_content = nevigate_technical_table(grouped[idx])
        elif slug == "nevigate" and title.startswith("Membership of Professional Bodies"):
            section_content = nevigate_membership_table(grouped[idx])
        elif slug == "nevigate" and title == "Computer / Software Skills":
            section_content = nevigate_computer_table(grouped[idx])
        elif slug == "nevigate" and title == "Awards":
            section_content = nevigate_awards_table(grouped[idx])
        elif slug == "nevigate" and title == "Employment History":
            section_content = nevigate_employment_table(grouped[idx], grouped[10])
        elif slug == "nevigate" and title == "References Details":
            section_content = nevigate_references_table(grouped[idx])
        elif slug == "nevigate" and title == "Nevigate Personal Data Consent for Job Applicants":
            section_content = Spacer(1, 1)
        elif slug == "nevigate" and title == "Additional Information":
            section_content = nevigate_additional_table(grouped[idx])
        elif slug == "nevigate" and title == "Applicant Declaration":
            declaration_items = grouped[idx]
            section_content = Spacer(1, 1)
        elif slug == "nevigate" and title == "Nevigate Personal Data Consent for Job Applicants":
            section_content = nevigate_consent_table(grouped[idx])
        elif slug == "nevigate" and title == "Activities / Interest / Hobbies":
            section_content = raddish_writing_box(grouped[idx], height=28*mm)
        else:
            # Keep section tables compact so multiple related Nevigate
            # sections can fit together on their assigned page without large
            # artificial blank rows or forced page overflow.
            section_content = qa_table(grouped[idx], width=section_width) if grouped[idx] else Paragraph("—", styles["muted"])
        # Keep the historical framed content for other companies. For
        # Nevigate, do not create an outer one-cell table around nested tables:
        # ReportLab cannot split a tall nested cell across pages.
        content_box = None
        if slug == "raddish":
            # Raddish tables already draw their own borders. Do not wrap them
            # in a second bordered table; that creates offset/double borders.
            content_box = section_content
        elif slug != "nevigate":
            content_box = Table([[section_content]], colWidths=[section_width], splitByRow=1)
            content_box.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                ("BOX", (0, 0), (-1, -1), 0.55, LINE),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]))
        # Do not KeepTogether the whole section. Large tables are allowed
        # to flow/split naturally, preventing artificial blank areas at the
        # bottom of pages while preserving every question and answer.
        if slug == "raddish" and title in {
            "Family Information (Parents, Brothers. Sisters, Spouse, Children)",
            "Education",
            "Other Academic or Professional Qualifications (Including training courses attended)",
            "Professional Memberships (Technical, Professional or Occupation Training etc...)",
            "Language Proficiency",
            "Employment History",
            "Reference Details",
            "Additional Information",
            "Other Information",
            "Applicant Declaration",
        }:
            # Let Raddish tables split naturally across pages. Keeping an
            # entire table together can push it to the next page and leave a
            # large blank area at the bottom of the current page.
            story.append(section_header(title, icon, subtitles.get(title)))
            story.append(content_box)
        elif slug == "nevigate" and title == "Personal Information":
            # Keep the title with the first content flowable, but do not wrap
            # the full personal-information section in KeepTogether or a Table.
            story.append(section_header("PERSONAL PARTICULARS", icon, "Please Write in Block Letters"))
            if isinstance(section_content, (list, tuple)):
                story.extend(item for item in section_content if item is not None)
            elif section_content is not None:
                story.append(section_content)
        elif slug == "nevigate":
            # Append the original flowables directly so long tables can split.
            if isinstance(section_content, (list, tuple)):
                story.extend(item for item in section_content if item is not None)
            elif section_content is not None:
                story.append(section_content)
        else:
            story.append(content_box)

        if title == "Applicant Declaration":
            signature_files = ctx.get("files_by_field") or {}
            signature = _first_file(signature_files, "applicant_signature", "signature_of_applicant", "declaration_signature")
            if not signature:
                signature = next((file_value for file_key, file_value in signature_files.items()
                                 if "applicant" in str(file_key).casefold() and "signature" in str(file_key).casefold()
                                 and file_value), None)
            if signature and slug not in {"raddish", "nevigate"}:
                sig_card = Table([[_file_card(styles, "Applicant Signature", signature, max_width=62 * mm, max_height=32 * mm)]], colWidths=[section_width], hAlign="LEFT")
                sig_card.leftIndent = -4 * mm
                sig_card.setStyle(TableStyle([
                    ("BOX", (0, 0), (-1, -1), 0.5, LINE), ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]))
                story.append(sig_card)
            if slug == "raddish":
                story.append(Paragraph("I hereby confirm that the information stated above is true and accurate. I understand that false information may be grounds for not hiring me or for immediate termination of employment at any point in the future if I am hired.", styles["body"]))
            else:
                if slug == "nevigate":
                    # Keep the certification/declaration text together on the
                    # next page rather than leaving a stray line at the foot
                    # of page 4.
                    # Keep the declaration directly after Additional Information
                    # on the fifth Nevigate application page.
                    story.append(Paragraph("I certify that the above information is correct and can be treated as part of any subsequent contract of my employment made between the employer and me.", styles["body"]))
                    story.append(Spacer(1, 2 * mm))
                    story.append(Paragraph("I understand that should I have willfully suppressed or falsely stated any material information, my application would be disqualified, or if I am employed by the Company, I would be liable to dismissal immediately without any reason assigned.", styles["body"]))
                    story.append(Spacer(1, 2 * mm))
                    story.append(Paragraph("I understand to inform the employer should there be any change in the above information after my employment.", styles["body"]))
                else:
                    story.append(Paragraph("I certify that the above information is correct and can be treated as part of any subsequent contract of my employment made between the employer and me. I understand that should I have willfully suppressed or falsely stated any material information, my application would be disqualified, or if I am employed by the Company, I would be liable to dismissal immediately without any reason assigned. I understand to inform the employer should there be any change in the above information after my employment.", styles["body"]))

                if slug == "nevigate":
                    def declaration_answer(*terms):
                        for label, answer in grouped[idx]:
                            if any(term in norm(label) for term in terms):
                                value = nevigate_text((label, answer))
                                if value:
                                    return value
                        return ""
                    saved = ctx.get("form_saved_data") or fields
                    declaration_date_value = str(saved.get("declaration_date", "") or declaration_answer("declaration date") or "")
                    signature_files = ctx.get("files_by_field") or {}
                    signature_upload = _first_file(signature_files, "applicant_signature", "signature_of_applicant", "declaration_signature")
                    if not signature_upload:
                        signature_upload = next((file_value for file_key, file_value in signature_files.items()
                                                if "applicant" in str(file_key).casefold() and "signature" in str(file_key).casefold()
                                                and file_value), None)
                    # Signature is an uploaded image, not the declaration_name text field.
                    signature_label_style = ParagraphStyle(
                        "NevigateSignatureLabel", parent=styles["value"],
                        fontName="Helvetica-Bold", fontSize=8.2, leading=10,
                    )
                    signature_image = (_file_flowable(styles, signature_upload,
                                                       max_width=42 * mm, max_height=16 * mm)
                                       if signature_upload else Paragraph("", styles["value"]))
                    signature_cell = Table(
                        [[Paragraph("Signature of Applicant", signature_label_style), signature_image]],
                        colWidths=[34 * mm, 48 * mm],
                    )
                    signature_cell.setStyle(TableStyle([
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 2),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
                        ("TOPPADDING", (0, 0), (-1, -1), 2),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                    ]))
                    def attached_tick(*terms):
                        for key, raw in fields.items():
                            label = norm(field_labels.get(key, ""))
                            if any(term in label for term in terms) and str(raw or "").strip().casefold() in {"true", "1", "yes", "on", "option1"}:
                                return "✓"
                        return ""
                    sig_table = Table([
                       [signature_cell, Paragraph(f"{_escape(declaration_date_value)}<br/>(Date)", styles["value"])],
                       [Paragraph("<b>Please tick and attached the following:</b>", styles["value"]), ""],
                       [Paragraph(f"[{attached_tick('recent passport size photograph')}] Recent passport size photograph", styles["value"]), Paragraph(f"[{attached_tick('resume')}] Resume", styles["value"])],
                       [Paragraph(f"[{attached_tick('testimonials references')}] Testimonials / References (Photocopy)", styles["value"]), Paragraph(f"[{attached_tick('degree diploma certificates')}] Degree/Diploma/Certificates", styles["value"])],
                       [Paragraph(f"[{attached_tick('transcripts secondary university results')}] Transcripts of Secondary/University Results", styles["value"]), Paragraph("<i>Documents attached are non-returnable</i>", styles["muted"])]],
                       colWidths=[section_width * .58, section_width * .42])
                    sig_table.setStyle(TableStyle([
                        ("SPAN", (0, 1), (1, 1)),
                        ("BOX", (0, 1), (-1, -1), .55, colors.black),
                        ("INNERGRID", (0, 1), (-1, -1), .35, colors.black),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 5),
                        ("TOPPADDING", (0, 0), (-1, -1), 5),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ]))
                    story.append(sig_table)

        if title == "Nevigate Personal Data Consent for Job Applicants":
            # Start Nevigate Global Consent on a fresh page.
            # The application form and declaration remain on pages 1–5;
            # Global Consent begins at the top of page 6.
            story.append(PageBreak())
            story.append(Paragraph(
                "NEVIGATE GLOBAL NETWORK SDN. BHD. (1038208M)<br/>"
                "APPLICANT CONSENT FORM FOR COLLECTION OF PERSONAL DATA<br/>"
                "FROM THIRD PARTIES",
                ParagraphStyle("NevigatePDPAHeading", parent=styles["section"],
                               fontName="Helvetica-Bold", fontSize=10, leading=13,
                               alignment=TA_CENTER, textColor=colors.black, spaceAfter=5)
            ))
            consent_style = ParagraphStyle(
                "NevigateConsentBody", parent=styles["body"],
                fontSize=8, leading=10.5, spaceBefore=2, spaceAfter=4,
                textColor=colors.black,
            )
            consent_paragraphs = [
                "The purpose of this letter are explicitly inform you and to obtain your express consent to the collection of your personal data including your sensitive personal data (as defined under the Personal Data Protection Act 2010 (&ldquo;PDPA&rdquo;) (&ldquo;Personal Data&rdquo;) by NEVIGATE GLOBAL NETWORK SDN.BHD. from third parties in the course of or in relation to your application for recruitment by employment with us (&ldquo;Collection&rdquo;).",
                "NEVIGATE GLOBAL NETWORK SDN.BHD. may obtain your Personal Data by conducting searches and verification on your background information, which may include information concerning your employment details and your employment history, your civil and criminality records, local language media information, credit records, driving license offence records, driving license verification, education, and credential verification, and any other background information on you as may be required by us (the &ldquo;Collected Personal Data&rdquo;) for purposes in relation to the processing and evaluation of your application for recruitment or employment by us.",
                "You hereby authorize NEVIGATE GLOBAL NETWORK SDN.BHD. and/or agents engaged by NEVIGATE GLOBAL NETWORK SDN.BHD. (the &ldquo;Agent&rdquo;) to contact various government agencies, any relevant corporations, former employers, educational institutions, consumer credit information agencies, law enforcement agencies, the courts and other Contributors (the Contributors&rdquo;) in order to obtain the Collected Personal data for the purposes as set out above.",
                "NEVIGATE GLOBAL NETWORK SDN.BHD. may release this consent form (as signed by you) to the Contributors and such other persons as may be necessary for the purposes of performing such searches and verification. The Agents may further to their collection of the Collected Information on our behalf, furnish to us a report containing the collected Personal Data (the &ldquo;Report&rdquo;). The Report shall be the property of the NEVIGATE GLOBAL NETWORK SDN.BHD.",
                "In signing this form, you confirm that your consent to the Collection is given voluntarily and shall remain valid and effective until and unless it is withdrawn by you by written notice. You are advised to obtain independent legal advice on your rights under the PDPA and the legal effect of this letter before signing this letter.",
            ]
            for paragraph in consent_paragraphs:
                story.append(Paragraph(paragraph, consent_style))
            pdpa_items = grouped[idx]
            def pdpa_value(*terms):
                for label, answer in pdpa_items:
                    if any(term in norm(label) for term in terms) and nevigate_text((label, answer)):
                        return nevigate_text((label, answer))
                return ""
            saved = ctx.get("form_saved_data") or fields
            pdpa_name = pdpa_value("consent name", "applicant name", "name") or str(saved.get("pdpa_name", saved.get("appname", "")) or "")
            pdpa_nric = pdpa_value("nric", "identity card") or str(saved.get("pdpa_nric", saved.get("appplace", "")) or "")
            pdpa_date = str(saved.get("pdpa_date", "") or pdpa_value("consent date", "date") or "")
            pdpa_day = pdpa_month = pdpa_year = ""
            if pdpa_date:
                match = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", pdpa_date.strip())
                if match:
                    pdpa_year, month_num, pdpa_day = match.groups()
                    try:
                        import calendar
                        pdpa_month = calendar.month_name[int(month_num)]
                    except (ValueError, IndexError):
                        pdpa_month = month_num
                else:
                    pdpa_day = pdpa_date
            pdpa_agreed = str(fields.get("pdpa_confirmed", "") or "").strip().casefold() in {"true", "1", "yes", "on", "option1"}
            story.append(Paragraph(f"Consent: {'✓ I agree' if pdpa_agreed else 'Not confirmed'}", styles["value"]))
            story.append(Spacer(1, 3 * mm))
            pdpa_signature = _first_file(ctx.get("files_by_field") or {}, "pdpa_signature")
            # Keep the signature image immediately beside its label, with all
            # three date values continuing on the same horizontal line.
            signature_image = (
                _file_flowable(styles, pdpa_signature, max_width=40 * mm, max_height=16 * mm)
                if pdpa_signature else Paragraph("________________", styles["body"])
            )
            date_label_style = styles["small"] if "small" in styles else styles["body"]
            pdpa_signature_row = Table(
                [[
                    Paragraph("<b>Signature:</b>", styles["body"]),
                    signature_image,
                    Paragraph("Dated this:", date_label_style),
                    Paragraph(_escape(pdpa_day or "________"), date_label_style),
                    Paragraph("Month of:", date_label_style),
                    Paragraph(_escape(pdpa_month or "__________"), date_label_style),
                    Paragraph("Year of:", date_label_style),
                    Paragraph(_escape(pdpa_year or "________"), date_label_style),
                ]],
                colWidths=[
                    19 * mm, 41 * mm, 19 * mm, 12 * mm,
                    19 * mm, 20 * mm, 16 * mm, section_width - 146 * mm,
                ],
            )
            pdpa_signature_row.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 1),
                ("RIGHTPADDING", (0, 0), (-1, -1), 1),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ]))
            story.append(pdpa_signature_row)
            story.append(Spacer(1, 3 * mm))
            # Start Name directly under the "S" of Signature; place NRIC
            # on the next line, with its label aligned to Name.
            pdpa_identity_row = Table(
                [
                    [
                        Paragraph("<b>Name:</b>", styles["body"]),
                        Paragraph(_escape(pdpa_name or "____________________________"), styles["body"]),
                        "",
                    ],
                    [
                        Paragraph("<b>NRIC:</b>", styles["body"]),
                        Paragraph(_escape(pdpa_nric or "________________________"), styles["body"]),
                        "",
                    ],
                ],
                colWidths=[
                    19 * mm,
                    12 * mm,
                    section_width - 31 * mm,
                ],
            )
            pdpa_identity_row.setStyle(TableStyle([
                ("SPAN", (1, 0), (2, 0)),
                ("SPAN", (1, 1), (2, 1)),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 1),
                ("RIGHTPADDING", (0, 0), (-1, -1), 1),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
            ]))
            story.append(pdpa_identity_row)
        story.append(Spacer(1, 3 if slug == "raddish" else 0))

    if not docs_inserted:
        story.extend(documents_block())
    return story


def _on_page_nevigate(canvas, doc):
    """Draw the Nevigate logo at the top of continuation pages."""
    _on_page(canvas, doc)
    try:
        logo_path = IMAGES_DIR / "nevigate_connecting_you_globally_logo.png"
        if logo_path.exists():
            canvas.saveState()
            canvas.drawImage(str(logo_path), 10 * mm, A4[1] - 18 * mm,
                             width=38 * mm, height=16 * mm,
                             preserveAspectRatio=True, mask="auto")
            canvas.restoreState()
    except Exception:
        pass


def _on_page_raddish(canvas, doc):
    """Draw the Raddish company name and confidentiality line on every continuation page."""
    _on_page(canvas, doc)
    canvas.saveState()
    try:
        top_y = A4[1] - 7 * mm
        canvas.setFillColor(INK)
        canvas.setFont("Helvetica-Bold", 8.2)
        canvas.drawString(15 * mm, top_y, "RADDISH TECHNOLOGY SDN BHD (1090126-D)")
        canvas.setFont("Helvetica-Bold", 8.0)
        canvas.drawRightString(A4[0] - 15 * mm, top_y, "PRIVATE & CONFIDENTIAL")
        canvas.setStrokeColor(LINE)
        canvas.setLineWidth(0.35)
        canvas.line(15 * mm, top_y - 3 * mm, A4[0] - 15 * mm, top_y - 3 * mm)
    finally:
        canvas.restoreState()


def build_application_pdf(app, ctx):
    buffer = BytesIO()

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=(
            17 * mm
            if (
                (ctx.get("form_slug") or "").lower() == "nevigate"
                or "nevigate" in ((app.company.name if app.company else "").casefold())
            )
            else (
                18 * mm
                if (
                    (ctx.get("form_slug") or "").lower() == "raddish"
                    or "raddish" in ((app.company.name if app.company else "").casefold())
                )
                else (
                    9 * mm
                    if (
                        (ctx.get("form_slug") or "").lower() in {"macro", "macrokiosk", "macro_kiosk"}
                        or "macrokiosk" in ((app.company.name if app.company else "").casefold())
                    )
                    else 14 * mm
                )
            )
        ),
        bottomMargin=(
            9 * mm
            if (
                (ctx.get("form_slug") or "").lower() in {"macro", "macrokiosk", "macro_kiosk"}
                or "macrokiosk" in ((app.company.name if app.company else "").casefold())
            )
            else 14 * mm
        ),
        title=f"Employment Application - {app.id}",
    )

    styles = _styles()
    company = (app.company.name if app.company else "Application").strip()
    form_slug = (ctx.get("form_slug") or "").lower()

    pdf_fields = ctx.get("fields") or {}
    position_applied = (
        ctx.get("occupation_label")
        or pdf_fields.get("position_applied")
        or pdf_fields.get("position")
        or pdf_fields.get("job_position")
        or pdf_fields.get("applied_position")
        or ""
    )
    if form_slug == "raddish" and not str(position_applied or "").strip():
        raddish_data = _raddish_nevigate_data(app, "raddish")
        if isinstance(raddish_data, dict):
            for key in (
                "position_applied_for",
                "position_applied",
                "position",
                "job_position",
                "applied_position",
            ):
                candidate_position = raddish_data.get(key)
                if isinstance(candidate_position, (list, tuple)):
                    candidate_position = ", ".join(
                        str(item) for item in candidate_position if str(item).strip()
                    )
                if str(candidate_position or "").strip():
                    position_applied = candidate_position
                    break
    if form_slug == "raddish" or "raddish" in company.casefold():
        raddish_files = ctx.get("files_by_field") or {}
        raddish_photo = _first_file(
            raddish_files,
            "passport_photo", "passport_size_photo", "raddish_passport_photo",
            "upload_photo", "photo", "candidate_photo",
        )
        # Some Raddish submissions expose uploads through app.files rather than
        # files_by_field. Use the real uploaded object as the header photo when
        # the saved field map does not contain it.
        if not raddish_photo:
            try:
                raddish_all_files = list(app.files.all().order_by("uploaded_at", "id"))
            except Exception:
                raddish_all_files = []
            for uploaded in raddish_all_files:
                field_name = re.sub(
                    r"[^a-z0-9]", "",
                    str(getattr(uploaded, "field_name", "") or "").casefold(),
                )
                filename = re.sub(r"[^a-z0-9]", "", _uploaded_name(uploaded).casefold())
                if any(token in field_name for token in ("signature", "signatory", "pdpa")):
                    continue
                if any(token in field_name for token in ("passportphoto", "passportsizephoto", "raddishpassportphoto", "candidatephoto")):
                    raddish_photo = uploaded
                    break
                if "passportphoto" in filename or "passportsize" in filename:
                    raddish_photo = uploaded
                    break
        if not raddish_photo:
            for file_key, uploaded in raddish_files.items():
                normalized = re.sub(r"[^a-z0-9]", "", str(file_key).casefold())
                filename = re.sub(r"[^a-z0-9]", "", _uploaded_name(uploaded).casefold())
                if ("photo" in normalized or "passport" in normalized) and not any(token in normalized for token in ("signature", "signatory", "pdpa")):
                    raddish_photo = uploaded
                    break
                if ("photo" in filename or "passport" in filename) and "signature" not in filename:
                    raddish_photo = uploaded
                    break
        if not raddish_photo:
            # Generic upload-field fallback for installations where the passport
            # photo is not saved under a passport/photo field name. Prefer a
            # portrait image and never use signature/PDPA/CV files.
            candidates = []
            candidates.extend(raddish_all_files)
            for uploaded in raddish_files.values():
                if uploaded not in candidates:
                    candidates.append(uploaded)
            for uploaded in candidates:
                field_norm = re.sub(r"[^a-z0-9]", "", str(getattr(uploaded, "field_name", "") or "").casefold())
                filename_norm = re.sub(r"[^a-z0-9]", "", _uploaded_name(uploaded).casefold())
                if any(token in field_norm or token in filename_norm for token in ("signature", "signatory", "pdpa", "resume", "cv")):
                    continue
                if Path(_uploaded_name(uploaded)).suffix.casefold() not in IMAGE_EXTS:
                    continue
                path = _uploaded_path(uploaded)
                if not path:
                    continue
                try:
                    from PIL import Image as PilImage
                    with PilImage.open(path) as im:
                        width, height = im.size
                    if height >= width * 1.05:
                        raddish_photo = uploaded
                        break
                except Exception:
                    continue
            if not raddish_photo:
                for uploaded in candidates:
                    field_norm = re.sub(r"[^a-z0-9]", "", str(getattr(uploaded, "field_name", "") or "").casefold())
                    filename_norm = re.sub(r"[^a-z0-9]", "", _uploaded_name(uploaded).casefold())
                    if any(token in field_norm or token in filename_norm for token in ("signature", "signatory", "pdpa", "resume", "cv")):
                        continue
                    if Path(_uploaded_name(uploaded)).suffix.casefold() in IMAGE_EXTS and _uploaded_path(uploaded):
                        raddish_photo = uploaded
                        break

        story = [_brand_header_raddish_nevigate(styles, "raddish", position_applied, passport_photo=raddish_photo)]
        story.extend(_build_raddish_nevigate(styles, app, ctx, "raddish"))
    elif form_slug == "nevigate" or "nevigate" in company.casefold():
        nevigate_photo = _find_nevigate_passport_photo(app, ctx)
        # _brand_header_raddish_nevigate() returns a list of ReportLab
        # flowables. Extend the story with those flowables directly; wrapping
        # the returned list in [...] creates a nested list, which ReportLab
        # cannot process (it expects each story item to be a Flowable).
        story = _brand_header_raddish_nevigate(
            styles, "nevigate", position_applied, ctx.get("fields") or {},
            passport_photo=nevigate_photo,
        )
        story.extend(_build_raddish_nevigate(styles, app, ctx, "nevigate"))
    else:
        is_tecforte_pdf = form_slug == "tecforte" or "tecforte" in company.casefold()
        tecforte_photo = None
        if is_tecforte_pdf:
            tec_files = ctx.get("files_by_field") or {}
            tecforte_photo = _first_file(
                tec_files,
                "upload_photo", "tecforte_photo", "tec_photo",
                "passport_photo", "passport_size_photo", "tecforte_passport_photo",
            )
            if not tecforte_photo:
                for file_key, uploaded in tec_files.items():
                    normalized = re.sub(r"[^a-z0-9]", "", str(file_key).casefold())
                    filename = _uploaded_name(uploaded).casefold()
                    if "photo" in normalized and not any(x in normalized for x in ("signature", "signatory")):
                        tecforte_photo = uploaded
                        break
                    if "photo" in filename and "signature" not in filename:
                        tecforte_photo = uploaded
                        break
        story = [_brand_header(
            styles, company, form_slug, position_applied,
            tecforte_photo=tecforte_photo if is_tecforte_pdf else None
        )]
        if is_tecforte_pdf:
            story.extend(_build_tecforte(styles, app, ctx))
        elif form_slug == "insitemy" or "insite" in company.lower():
            story.extend(_build_insite(styles, app, ctx))
        else:
            story.extend(_build_macro(styles, app, ctx))

    # HR-only Office Use tables for Macro Kiosk and InsiteMy. Candidate PDFs
    # never include these sections. The stored values are read from their
    # dedicated namespaces (InsiteMy) or root keys (Macro Kiosk).
    if _hr_view(ctx):
        company_key = re.sub(r"[^a-z0-9]", "", company.casefold())
        data = app.data if isinstance(app.data, dict) else {}
        if form_slug == "macro_kiosk" or "macrokiosk" in company_key:
            macro_office_keys = [
                "office_additional_comments", "office_affirmed_by", "office_age",
                "office_appointment_benefits", "office_appointment_company",
                "office_appointment_department", "office_appointment_designation",
                "office_appointment_grade", "office_appointment_salary",
                "office_appointment_start_date", "office_approved_by",
                "office_current_address", "office_dob", "office_email",
                "office_executive_approval", "office_first_comments",
                "office_first_interviewed_by", "office_first_result",
                "office_full_name", "office_handphone", "office_house_phone",
                "office_human_capital", "office_identity_card",
                "office_major_shortcomings", "office_marital_status",
                "office_nationality", "office_office_phone",
                "office_permanent_address", "office_place_of_birth",
                "office_reference_comments", "office_reference_company",
                "office_reference_date", "office_reference_relationship",
                "office_reference_spoken_to", "office_second_comments",
                "office_second_interviewed_by", "office_second_result",
                "office_sex", "office_verbal_police_vetting",
                "office_vetting_conducted_by", "office_vetting_date",
            ]
            macro_office_keys += [f"office_interview_{n}_{suffix}" for n in range(1, 7) for suffix in ("rating", "remarks")]
            macro_office_keys += [f"office_family_{kind}_{n}" for n in range(1, 8) for kind in ("age", "name", "occupation", "work", "relationship")]
            office_data = data
            # MacroKiosk PDF: do not append the generic Office Use Only field dump.
            # The Appointment table is rendered separately inside _build_macro.
            office_title = "FOR OFFICE USE ONLY"
            office_logo = "interview.png"
            office_pairs = []
        elif form_slug == "insitemy" or "insitemy" in company_key:
            office_data = data.get("insitemy_office_use", {})
            office_data = office_data if isinstance(office_data, dict) else {}
            office_logo = "interview.png"

            # Keep the original InsiteMY Office Use section boundaries in the
            # downloaded PDF instead of flattening every field into one generic
            # table. These are the same keys saved by views.py and the HR form.
            def office_value(key):
                value = office_data.get(key, "")
                if isinstance(value, bool):
                    return "Yes" if value else ""
                if isinstance(value, (list, tuple)):
                    return ", ".join(str(item) for item in value if str(item).strip())
                return value

            office_sections = [
                ("FOR OFFICE USE", [
                    ("Insite MY.Com Sdn Bhd", office_value("company_insite_my_com")),
                    ("Insite MY Innovations Sdn Bhd", office_value("company_insite_my_innovations")),
                    ("Insite MY Systems Sdn Bhd", office_value("company_insite_my_systems")),
                    ("OrangeFIN Asia Sdn Bhd", office_value("company_orangefin_asia")),
                    ("IQ / IT Test Score (%)", office_value("iq_it_test_score")),
                    ("DISC Personality Test - D", office_value("disc_d")),
                    ("DISC Personality Test - I", office_value("disc_i")),
                    ("DISC Personality Test - S", office_value("disc_s")),
                    ("DISC Personality Test - C", office_value("disc_c")),
                    ("Interviewer 1", office_value("interviewer_1")),
                    ("Interviewer 2", office_value("interviewer_2")),
                    ("To Hire?", office_value("to_hire")),
                    ("Position Offered", office_value("position_offered")),
                    ("Salary Offered (RM)", office_value("salary_offered")),
                    ("Reporting to / Team", office_value("reporting_to_team")),
                    ("Basic", office_value("basic_salary")),
                    ("Start Date", office_value("start_date")),
                    ("Others", office_value("salary_others")),
                ]),
                ("EVALUATION FROM HIRING MANAGER", [
                    ("Interviewer #1 - Name", office_value("hiring_manager_interviewer_1_name")),
                    ("Interviewer #1 - Date", office_value("hiring_manager_interviewer_1_date")),
                    ("Interviewer #2 - Name", office_value("hiring_manager_interviewer_2_name")),
                    ("Interviewer #2 - Date", office_value("hiring_manager_interviewer_2_date")),
                ]),
                ("CEO / COO'S APPROVAL", [
                    ("CEO / COO's Signature", office_value("ceo_coo_signature")),
                    ("CEO / COO's Name", office_value("ceo_coo_name")),
                    ("Date", office_value("ceo_coo_date")),
                ]),
                ("FOR HUMAN RESOURCES USE", [
                    ("Salary comparison with current staff", office_value("salary_comparison_current_staff")),
                    ("HR suggestion (salary package / position title / team, etc.)", office_value("hr_suggestion")),
                    ("Candidate's BMI", office_value("candidate_bmi") or (ctx.get("pi") or {}).get("bmi", "")),
                    ("HR's Signature", office_value("hr_signature")),
                    ("HR Name", office_value("hr_name")),
                    ("Date", office_value("hr_date")),
                ]),
                ("FINAL DECISION BY HR MANAGER", [
                    ("HRM's Signature", office_value("hr_manager_signature")),
                    ("HR Name", office_value("hr_manager_name")),
                    ("Date", office_value("hr_manager_date")),
                ]),
            ]
            for section_title, section_pairs in office_sections:
                # Always retain every original field label, including blank
                # fields, so the PDF can be checked against the source form.
                story.extend(_section(
                    styles,
                    section_title,
                    _field_grid(styles, section_pairs, columns=3, width=CONTENT_COL),
                    logo=office_logo,
                    logo_width=20 * mm,
                    logo_height=20 * mm,
                ))
            office_pairs = []
        else:
            office_pairs = []
        if office_pairs:
            populated = [(label, value) for label, value in office_pairs if value is not None and str(value).strip()]
            # Display saved HR entries, while retaining a clean blank table when
            # the office section has not yet been completed. Split into manageable
            # table chunks so ReportLab can paginate long HR sections safely.
            display_pairs = populated or office_pairs
            office_chunks = [display_pairs[i:i + 12] for i in range(0, len(display_pairs), 12)]
            # Each chunk is a separate section/card. The original one-card layout
            # nests a 30+ row table inside multiple one-row tables, preventing
            # ReportLab from splitting it and causing LayoutError on long HR PDFs.
            for chunk_index, chunk in enumerate(office_chunks):
                chunk_title = office_title if chunk_index == 0 else f"{office_title} (CONTINUED)"
                office_table = _field_grid(styles, chunk, columns=3, width=CONTENT_COL)
                story.extend(_section(styles, chunk_title, office_table, logo=office_logo,
                                     logo_width=20 * mm, logo_height=20 * mm))

    if form_slug == "raddish" or "raddish" in company.casefold():
        doc.build(story, onFirstPage=_on_page, onLaterPages=_on_page_raddish)
    elif form_slug == "nevigate" or "nevigate" in company.casefold():
        doc.build(story, onFirstPage=_on_page, onLaterPages=_on_page_nevigate)
    else:
        doc.build(
            story,
            onFirstPage=_on_page,
            onLaterPages=_on_page,
        )

    try:
        uploaded_files = list(app.files.all().order_by("uploaded_at", "id"))
    except Exception:
        uploaded_files = list(ctx.get("uploaded_files") or [])
    if form_slug in {"macro", "macrokiosk", "macro_kiosk"} or "macrokiosk" in company.casefold():
        # The MacroKiosk passport photo is embedded in its small photo box;
        # all other uploaded documents remain separate appended attachments.
        uploaded_files = [
            uploaded for uploaded in uploaded_files
            if str(getattr(uploaded, "field_name", "") or "") not in {
                "macro_doc_1_1",  # passport photo is already shown in its small photo box
                "macro_doc_5_1",  # applicant signature stays in its small signature box
            }
        ]
    if form_slug == "tecforte" or "tecforte" in company.casefold():
        uploaded_files = [
            uploaded for uploaded in uploaded_files
            if "photo" not in re.sub(
                r"[^a-z0-9]", "",
                str(getattr(uploaded, "field_name", "") or "").casefold()
            )
            or any(token in re.sub(
                r"[^a-z0-9]", "",
                str(getattr(uploaded, "field_name", "") or "").casefold()
            ) for token in ("signature", "signatory"))
        ]
    if form_slug == "nevigate" or "nevigate" in company.casefold():
        # Nevigate's passport-size photo is embedded in the original small box;
        # all other uploaded documents remain appended as separate attachments.
        def _is_nevigate_inline_signature(uploaded):
            field = re.sub(r"[^a-z0-9]", "", str(getattr(uploaded, "field_name", "") or "").casefold())
            filename = re.sub(r"[^a-z0-9]", "", _uploaded_name(uploaded).casefold())
            return any(token in field or token in filename for token in (
                "applicantsignature", "signatureofapplicant", "declarationsignature",
                "pdpasignature", "signatureupload", "signatureimage",
            ))
        nevigate_inline_files = [
            item for key, item in (ctx.get("files_by_field") or {}).items()
            if item and any(token in str(key).casefold() for token in (
                "applicant_signature", "signature_of_applicant",
                "declaration_signature", "pdpa_signature",
            ))
        ]
        inline_file_ids = {getattr(item, "id", None) for item in nevigate_inline_files if getattr(item, "id", None) is not None}
        inline_file_paths = {_uploaded_path(item) for item in nevigate_inline_files if _uploaded_path(item)}
        def _is_same_nevigate_inline_file(uploaded):
            uid = getattr(uploaded, "id", None)
            upath = _uploaded_path(uploaded)
            return (uid is not None and uid in inline_file_ids) or (upath and upath in inline_file_paths)
        uploaded_files = [
            uploaded for uploaded in uploaded_files
            if not _is_nevigate_passport_photo(uploaded)
            and not _is_nevigate_inline_signature(uploaded)
            and not _is_same_nevigate_inline_file(uploaded)
            and not _is_inline_only_upload(uploaded)
        ]
    if form_slug == "raddish" or "raddish" in company.casefold():
        # Only the passport-size photo belongs in the small first-page photo box.
        # Every other Raddish upload remains a separate attachment page after
        # the application. This filtering is isolated to Raddish.
        def _is_raddish_passport_photo(uploaded):
            field_name = re.sub(
                r"[^a-z0-9]",
                "",
                str(getattr(uploaded, "field_name", "") or "").casefold(),
            )
            filename = re.sub(
                r"[^a-z0-9]",
                "",
                _uploaded_name(uploaded).casefold(),
            )
            if any(token in field_name for token in ("signature", "signatory", "pdpa")):
                return False
            return (
                "passportphoto" in field_name
                or "passportsizephoto" in field_name
                or "raddishpassportphoto" in field_name
                or "candidatephoto" in field_name
                or "passportphoto" in filename
                or "passportsize" in filename
            )

        def _is_same_raddish_photo(uploaded):
            # The photo selected for the small passport-photo box may be stored
            # under a generic upload field/name. Compare the actual upload too,
            # not only its field name, so it is never appended as a full page.
            if uploaded is raddish_photo:
                return True
            uploaded_id = getattr(uploaded, "id", None)
            photo_id = getattr(raddish_photo, "id", None) if raddish_photo else None
            if uploaded_id is not None and photo_id is not None and uploaded_id == photo_id:
                return True
            uploaded_path = _uploaded_path(uploaded)
            photo_path = _uploaded_path(raddish_photo) if raddish_photo else None
            return bool(uploaded_path and photo_path and uploaded_path == photo_path)

        def _is_raddish_inline_signature(uploaded):
            field_name = re.sub(r"[^a-z0-9]", "", str(getattr(uploaded, "field_name", "") or "").casefold())
            filename = re.sub(r"[^a-z0-9]", "", _uploaded_name(uploaded).casefold())
            return any(token in field_name or token in filename for token in (
                "applicantsignature", "signatureofapplicant", "declarationsignature"
            ))

        uploaded_files = [
            uploaded for uploaded in uploaded_files
            if not _is_same_raddish_photo(uploaded)
            and not _is_raddish_passport_photo(uploaded)
            and not _is_raddish_inline_signature(uploaded)
            and not _is_inline_only_upload(uploaded)
        ]

    final_pdf = _append_uploaded_pdfs(
        buffer.getvalue(),
        uploaded_files,
        page_header=(
            "raddish" if (form_slug == "raddish" or "raddish" in company.casefold())
            else "nevigate" if (form_slug == "nevigate" or "nevigate" in company.casefold())
            else None
        ),
        passport_photo=(
            nevigate_photo
            if (form_slug == "nevigate" or "nevigate" in company.casefold())
            else None
        ),
    )

    response = HttpResponse(final_pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="application_{app.id}.pdf"'
    return response

def _build_macro(styles, app, ctx):
    fields = ctx.get("fields") or {}
    files = ctx.get("files_by_field") or {}
    candidate_name = app.candidate.full_name if app.candidate else ""
    story = []

    def macro_section(*args, **kwargs):
        """MacroKiosk-only section spacing; leaves shared company styles untouched."""
        return [*_section(*args, **kwargs), Spacer(1, 5 * mm)]
    photo = _file_flowable(
        styles,
        _first_file(files, "macro_doc_1_1", "passport_photo"),
        25 * mm,
        32 * mm,
    )
    applied_style = ParagraphStyle(
        "MacroAppliedPosition", parent=styles["value"],
        fontName="Helvetica-Bold", fontSize=10, leading=13, textColor=INK,
    )
    # MacroKiosk only: make the combined position/photo row match the full
    # outer width of the Personal Particulars section (including its icon column).
    macro_photo_col = 32 * mm
    photo_box = Table(
        [[Paragraph("COLOR PHOTO", styles["label"])], [photo],
         [Paragraph("(Passport Size)", styles["muted"])]],
        colWidths=[macro_photo_col], rowHeights=[7 * mm, 34 * mm, 7 * mm],
    )
    photo_box.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.7, LINE),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    # MacroKiosk: use the display label prepared from section 1 so a
    # candidate-entered value for "Others" is included in the PDF.
    macro_position_label = (
        ctx.get("occupation_label")
        or fields.get("position_applied")
        or fields.get("position")
        or "—"
    )
    applied_box = Table([
        [Paragraph("POST APPLIED FOR", styles["label"])],
        [Paragraph(_escape(macro_position_label), applied_style)],
        [Paragraph("COMPANY", styles["label"])],
        [Paragraph("MacroKiosk Sdn Bhd", styles["value"])],
    ], colWidths=[PAGE_WIDTH - macro_photo_col], rowHeights=[7 * mm, 17 * mm, 7 * mm, 17 * mm])
    applied_box.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.7, LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.35, LINE),
        ("BACKGROUND", (0, 0), (-1, 0), HEADER_BG),
        ("BACKGROUND", (0, 2), (-1, 2), HEADER_BG),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    intro = Table([[applied_box, photo_box]], colWidths=[PAGE_WIDTH - macro_photo_col, macro_photo_col])
    intro.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(intro)
    # Personal Particulars: retain the existing icon/photo and all existing
    # field mappings, but render the candidate details in the original form's
    # bordered label/value table layout. Use black headings only in this
    # MacroKiosk table; shared styles for other company PDFs remain unchanged.
    macro_personal_head = ParagraphStyle(
        "MacroPersonalTableHead",
        parent=styles["table_head"],
        textColor=INK,
        fontName="Helvetica-Bold",
    )
    personal_rows = [
        [Paragraph("Full Name (as in Identity Card)", macro_personal_head),
         Paragraph(_escape(fields.get("name") or candidate_name or "—"), styles["value"])],
        [Paragraph("Permanent Home Address", macro_personal_head),
         Paragraph(_escape(fields.get("address") or "—"), styles["value"])],
        [Paragraph("Current Home Address", macro_personal_head),
         Paragraph(_escape(fields.get("address_2") or "—"), styles["value"])],
        [Paragraph("Date of Birth", macro_personal_head), Paragraph(_escape(fields.get("dob") or "—"), styles["value"]),
         Paragraph("Age", macro_personal_head), Paragraph(_escape(fields.get("age") or "—"), styles["value"]),
         Paragraph("Gender", macro_personal_head), Paragraph(_escape(fields.get("gender") or "—"), styles["value"])],
        [Paragraph("Place of Birth", macro_personal_head), Paragraph(_escape(fields.get("dob_2") or "—"), styles["value"]),
         Paragraph("Email", macro_personal_head), Paragraph(_escape(fields.get("email") or (app.candidate.email if app.candidate else "") or "—"), styles["value"])],
        [Paragraph("Identity Card No.", macro_personal_head), Paragraph(_escape(fields.get("passportnumber") or "—"), styles["value"]),
         Paragraph("Marital Status", macro_personal_head), Paragraph(_escape(fields.get("marital") or "—"), styles["value"]),
         Paragraph("Nationality", macro_personal_head), Paragraph(_escape(fields.get("nationality") or "—"), styles["value"])],
        [Paragraph("House Phone No.", macro_personal_head), Paragraph(_escape(fields.get("nationality_2") or "—"), styles["value"]),
         Paragraph("Office Phone No.", macro_personal_head), Paragraph(_escape(fields.get("nationality_3") or "—"), styles["value"]),
         Paragraph("Handphone No.", macro_personal_head), Paragraph(_escape(fields.get("nationality_4") or "—"), styles["value"])],
    ]
    # Match the full available content width used by the Position Applied For
    # row and the other MacroKiosk section tables.
    personal_table = Table(
        personal_rows,
        colWidths=[CONTENT_COL*.17, CONTENT_COL*.17, CONTENT_COL*.14,
                   CONTENT_COL*.16, CONTENT_COL*.14, CONTENT_COL*.22],
        repeatRows=0,
    )
    personal_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, LINE),
        ("BACKGROUND", (0, 0), (0, -1), HEADER_BG),
        ("BACKGROUND", (2, 3), (2, -1), HEADER_BG),
        ("BACKGROUND", (4, 3), (4, -1), HEADER_BG),
        ("SPAN", (1, 0), (-1, 0)), ("SPAN", (1, 1), (-1, 1)), ("SPAN", (1, 2), (-1, 2)),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.extend(macro_section(styles, "Personal Particulars", personal_table,
        logo="personal-details.png", compact=True))
    # Match the original MacroKiosk family-information table while retaining
    # the candidate's current individual relative fields (no values invented).
    family_header = ["Name", "Relationship", "Age", "Occupation", "Place of Work"]
    family_rows = [[Paragraph(x, styles["table_head"]) for x in family_header]]
    # Current MacroKiosk form stores repeatable rows as macro_family_N_* fields.
    # Retain support for existing applications that used one field per relative.
    for family_index in range(1, 21):
        prefix = f"macro_family_{family_index}_"
        values = [
            fields.get(prefix + "name", ""),
            fields.get(prefix + "relationship", ""),
            fields.get(prefix + "age", ""),
            fields.get(prefix + "occupation", ""),
            fields.get(prefix + "place_of_work", ""),
        ]
        if any(str(value or "").strip() for value in values):
            family_rows.append([Paragraph(_escape(str(value or "—")), styles["value"]) for value in values])
    if len(family_rows) == 1:
        family_entries = [
            ("father", "Father"), ("mother", "Mother"), ("spouse", "Spouse"),
            ("children", "Children"), ("brothers", "Brother"), ("sisters", "Sister"),
        ]
        for key, relation in family_entries:
            value = str(fields.get(key) or "").strip()
            if not any(str(v or "").strip() for v in (value, fields.get(f"{key}_age"), fields.get(f"{key}_occupation"), fields.get(f"{key}_place_of_work"), fields.get(f"{key}_work"))):
                continue
            family_rows.append([
                Paragraph(_escape(value or "—"), styles["value"]),
                Paragraph(_escape(relation), styles["value"]),
                Paragraph(_escape(fields.get(f"{key}_age") or "—"), styles["value"]),
                Paragraph(_escape(fields.get(f"{key}_occupation") or "—"), styles["value"]),
                Paragraph(_escape(fields.get(f"{key}_place_of_work") or fields.get(f"{key}_work") or "—"), styles["value"]),
            ])
    if len(family_rows) == 1:
        family_rows.append([Paragraph("—", styles["value"]) for _ in family_header])
    family_table = Table(
        family_rows,
        colWidths=[CONTENT_COL*.18, CONTENT_COL*.18, CONTENT_COL*.10,
                   CONTENT_COL*.24, CONTENT_COL*.30],
        repeatRows=1,
    )
    family_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, LINE),
        ("BACKGROUND", (0, 0), (-1, 0), TEAL),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.extend(macro_section(styles, "Family Information (Parents, Brothers, Sisters, Spouse, Children)",
        family_table,
        _field_grid(styles, [("How do you stay?", ctx.get("residence_label"))], 1), logo="family.png"))

    # MacroKiosk Add More rows are stored with repeat-group prefixes.
    # Read each section separately because fields such as height/location are
    # reused by Employment History and Education in the original HTML.
    macro_saved = ctx.get("saved_data", {}) if isinstance(ctx.get("saved_data"), dict) else {}
    macro_emp_section = macro_saved.get("macro_section_2", {}) if isinstance(macro_saved.get("macro_section_2"), dict) else {}
    macro_edu_section = macro_saved.get("macro_section_3", {}) if isinstance(macro_saved.get("macro_section_3"), dict) else {}

    def macro_text(value):
        if isinstance(value, (list, tuple)):
            parts = [str(v).strip() for v in value if str(v or "").strip()]
        elif value not in (None, ""):
            raw = str(value).strip()
            # Older repeat-row serialization sometimes joins the same field
            # value to itself (for example "NIH, NIH"). Remove exact repeats
            # without changing distinct comma-separated content.
            parts = [part.strip() for part in raw.split(",") if part.strip()]
        else:
            parts = []
        unique = []
        for part in parts:
            if part not in unique:
                unique.append(part)
        return ", ".join(unique)

    def macro_repeated_rows(section_data, group_number, field_names, base_data=None):
        records = []
        base = {name: macro_text((base_data or section_data).get(name, "")) for name in field_names}
        if any(base.values()):
            records.append(base)
        pattern = re.compile(r"^repeat" + str(group_number) + r"_row(\d+)_(.+)$")
        by_row = {}
        for saved_key, saved_value in section_data.items():
            match = pattern.match(str(saved_key))
            if not match:
                continue
            row_number, original_name = int(match.group(1)), match.group(2)
            # Repeated clones can include a legacy duplicate suffix.
            original_name = re.sub(r"__\d+$", "", original_name)
            if original_name in field_names:
                by_row.setdefault(row_number, {})[original_name] = macro_text(saved_value)
        for row_number in sorted(by_row):
            record = by_row[row_number]
            if any(record.values()):
                records.append({name: record.get(name, "") for name in field_names})
        # The first saved row can exist both as base fields and as repeat0_row0.
        # Keep one copy so the first employer/education entry is not printed twice.
        deduped = []
        seen = set()
        for record in records:
            signature = tuple(record.get(name, "") for name in field_names)
            if signature not in seen:
                seen.add(signature)
                deduped.append(record)
        return deduped

    emp_fields = ("datefrom", "dateto", "height", "location", "superior",
                  "position", "ssalary", "esalary", "reasons", "macro_2_text_1")
    employment_records = macro_repeated_rows(macro_emp_section, 0, emp_fields, macro_emp_section)
    emp_headers = ["Date From", "Date To", "Name of Employer", "Location",
                   "Name of Immediate Superior", "Position", "Start Salary", "End Salary",
                   "Reasons For Leaving", "Brief Job Description"]
    # Draw each cell on exactly one line. Text is gently scaled horizontally
    # to fit its equal-width column, rather than wrapping into uneven row heights.
    class MacroEmploymentOneLine(Flowable):
        def __init__(self, value, font_name="Helvetica", font_size=5.0,
                     color=INK, align="left"):
            Flowable.__init__(self)
            self.value = str(value or "—").replace("\n", " ").replace("\r", " ")
            self.font_name = font_name
            self.font_size = font_size
            self.color = color
            self.align = align
            # Match the normal table row height while keeping every cell single-line.
            self.height = 11.5

        def wrap(self, avail_width, avail_height):
            self.width = avail_width
            return avail_width, self.height

        def draw(self):
            c = self.canv
            c.saveState()
            c.setFillColor(self.color)
            c.setFont(self.font_name, self.font_size)
            text_width = c.stringWidth(self.value, self.font_name, self.font_size)
            usable_width = max(1, self.width - 3)
            scale_x = min(1.0, usable_width / max(text_width, 1))
            drawn_width = text_width * scale_x
            if self.align == "center":
                x = max(0, (self.width - drawn_width) / 2)
            else:
                x = 1.5
            c.translate(x, 1.2)
            c.scale(scale_x, 1)
            c.drawString(0, 0, self.value)
            c.restoreState()

    macro_emp_head_style = ParagraphStyle(
        "MacroEmploymentHead", parent=styles["table_head"], fontSize=6.2, leading=7.0,
        alignment=TA_CENTER,
    )
    macro_emp_value_style = ParagraphStyle(
        "MacroEmploymentValue", parent=styles["value"], fontSize=6.5, leading=7.2,
    )
    emp_rows = [[MacroEmploymentOneLine(h, font_name=macro_emp_head_style.fontName,
                  font_size=6.2, color=colors.white, align="center") for h in emp_headers]]
    for record in employment_records:
        values = [record["datefrom"], record["dateto"], record["height"], record["location"],
                  record["superior"], record["position"], record["ssalary"], record["esalary"],
                  record["reasons"], record["macro_2_text_1"]]
        emp_rows.append([MacroEmploymentOneLine(v, font_name=macro_emp_value_style.fontName,
                         font_size=6.5, color=INK) for v in values])
    if len(emp_rows) == 1:
        emp_rows.append([MacroEmploymentOneLine("—", font_size=6.5) for _ in emp_headers])
    # Use the original form's balanced column proportions, scaled to the full
    # available table width. Cells remain single-line and the table stays full-size.
    emp_width_weights = [9, 9, 17, 13, 17, 13, 10, 10, 15, 15]
    emp_width_total = sum(emp_width_weights)
    emp_widths = [CONTENT_COL * weight / emp_width_total for weight in emp_width_weights]
    emp_table = Table(emp_rows, colWidths=emp_widths, repeatRows=1, splitByRow=1)
    emp_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, LINE),
        ("BACKGROUND", (0, 0), (-1, 0), TEAL),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.extend(macro_section(styles, "Employment History",
        Paragraph("Give details of positions held, starting with your present employer including services in the national service, if any. If there is insufficient space, please continue on a separate sheet.", styles["muted"]),
        emp_table, logo="experience.png"))

    # MacroKiosk-only original-form tables. Keep the existing section icons,
    # field mappings and candidate-entered values; change presentation only.
    def macro_table(headers, rows, widths=None):
        table_rows = [[Paragraph(_escape(h), styles["table_head"]) for h in headers]]
        for row in rows:
            table_rows.append([Paragraph(_escape(str(v or "—")), styles["value"]) for v in row])
        table = Table(table_rows, colWidths=widths, repeatRows=1, splitByRow=1)
        table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.4, LINE),
            ("BACKGROUND", (0, 0), (-1, 0), TEAL),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        return table

    # The first Education row has dedicated field names. Map legacy saved
    # height/location keys to those names without touching Employment History
    # or Continuing Education data.
    education_section = dict(macro_edu_section)
    if not education_section.get("macro_edu_college"):
        education_section["macro_edu_college"] = education_section.get("height", "")
    if not education_section.get("macro_edu_location"):
        education_section["macro_edu_location"] = education_section.get("location", "")
    for saved_key, saved_value in list(education_section.items()):
        match = re.match(r"^(repeat1_row\d+)_(height|location)(__\d+)?$", str(saved_key))
        if match:
            suffix = "macro_edu_college" if match.group(2) == "height" else "macro_edu_location"
            new_key = f"{match.group(1)}_{suffix}{match.group(3) or ''}"
            education_section.setdefault(new_key, saved_value)

    education_fields = (
        "macro_edu_college", "macro_edu_location", "yearfrom", "yearto", "qualification"
    )
    education_records = macro_repeated_rows(
        education_section, 1, education_fields, education_section
    )
    education_rows = [
        [r["macro_edu_college"], r["macro_edu_location"], r["yearfrom"], r["yearto"], r["qualification"]]
        for r in education_records
    ]
    if not education_rows:
        education_rows = [["", "", "", "", ""]]
    story.extend(macro_section(styles, "Education", macro_table(
        ["School / College / University", "Location", "Year From", "Year To", "Qualification"],
        education_rows,
        [CONTENT_COL*.28, CONTENT_COL*.18, CONTENT_COL*.18, CONTENT_COL*.18, CONTENT_COL*.18],
    ), logo="college.png"))
    story.extend(macro_section(styles, "Continuing Education", macro_table(
        ["College / University", "Location", "Year From", "Year To", "Qualification"],
        [[fields.get("height_2"), fields.get("location_2"), fields.get("yearfrom_2"), fields.get("yearto_2"), fields.get("qualification_2")]],
        [CONTENT_COL*.28, CONTENT_COL*.18, CONTENT_COL*.18, CONTENT_COL*.18, CONTENT_COL*.18],
    ), logo="education.png"))
    story.extend(macro_section(styles, "Membership & Courses", macro_table(
        ["Membership (Professional Bodies, Social, Sport etc)", "Major Training Courses Attended (with date)"],
        [[fields.get("height_3"), fields.get("height_4")]],
        [CONTENT_COL*.50, CONTENT_COL*.50],
    ), logo="membership.png"))
    language_rows = [
        [
            Paragraph("Language / Dialect", styles["table_head"]),
            Paragraph("Speak", styles["table_head"]),
            Paragraph("Read", styles["table_head"]),
            Paragraph("Write", styles["table_head"]),
        ],
        [Paragraph("English", styles["value"]), Paragraph(_escape(fields.get("lang")), styles["value"]), Paragraph(_escape(fields.get("lang_2")), styles["value"]), Paragraph(_escape(fields.get("lang_3")), styles["value"])],
        [Paragraph("Malay", styles["value"]), Paragraph(_escape(fields.get("lang_4")), styles["value"]), Paragraph(_escape(fields.get("lang_5")), styles["value"]), Paragraph(_escape(fields.get("lang_6")), styles["value"])],
        [Paragraph("Chinese", styles["value"]), Paragraph(_escape(fields.get("lang_7")), styles["value"]), Paragraph(_escape(fields.get("lang_8")), styles["value"]), Paragraph(_escape(fields.get("lang_9")), styles["value"])],
        [Paragraph("Tamil", styles["value"]), Paragraph(_escape(fields.get("lang_10")), styles["value"]), Paragraph(_escape(fields.get("lang_11")), styles["value"]), Paragraph(_escape(fields.get("lang_12")), styles["value"])],
        [Paragraph(_escape(fields.get("lang_other") or fields.get("others") or fields.get("lang_other_2") or "Others"), styles["value"]), Paragraph(_escape(fields.get("lang_13") or fields.get("lang_16")), styles["value"]), Paragraph(_escape(fields.get("lang_14") or fields.get("lang_17")), styles["value"]), Paragraph(_escape(fields.get("lang_15") or fields.get("lang_18")), styles["value"])],
    ]
    language_col = CONTENT_COL / 4
    language_table = Table(language_rows, colWidths=[language_col] * 4)
    language_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), TEAL),
        ("BACKGROUND", (0, 1), (-1, -1), colors.white),
        ("BOX", (0, 0), (-1, -1), 0.3, LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.2, LINE),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story.extend(macro_section(styles, "Language / Dialect", language_table, logo="language.png"))
    story.extend(macro_section(styles, "Activities / Interest / Hobbies", macro_table(
        ["Activities / Interest / Hobbies"], [[fields.get("height_5")]], [CONTENT_COL],
    ), logo="hobbies.png", logo_width=22 * mm, logo_height=22 * mm))
    general_questions = [
        "Do you have any physical impairment?",
        "Have you had any serious or contagious illness prior to this application?",
        "Have you ever been in the service of this Company or its subsidiaries?",
        "Are you related to anyone working in this Company or its subsidiaries?",
        "Have you ever been dismissed or suspended from any position?",
        "Have you ever been convicted of criminal offences in the Court of Law?",
        "Have you ever been declared bankrupt?",
        "Are you currently engaged in any private businesses?",
        "Have you ever been involved with the use of any illegal drugs?",
        "Do you have a valid driving licence? What class?",
    ]
    general_rows = []
    for n, question in enumerate(general_questions, 1):
        if n == 10:
            # The current MacroKiosk form saves this as a radio field;
            # older records may still contain the paired checkbox fields.
            raw_answer = (
                fields.get("macro_driving_licence")
                or fields.get("macro_4_checkbox_19")
                or fields.get("macro_4_checkbox_20")
                or ""
            )
            answer_text = str(raw_answer or "").strip()
            answer_lower = answer_text.casefold()
            has_yes = answer_lower == "yes" or answer_lower.startswith("yes,")
            has_no = answer_lower == "no" or answer_lower.startswith("no,")
            licence_class = str(fields.get("elaborate_10") or "").strip()
            # Some display contexts already combine the answer and class.
            if not licence_class and has_yes and "," in answer_text:
                licence_class = answer_text.split(",", 1)[1].strip()
            elaborate_value = licence_class or "—"
            general_rows.append([
                question,
                "✓" if has_yes else "",
                "✓" if has_no else "",
                elaborate_value,
            ])
            continue

        yes_value = fields.get(f"macro_4_checkbox_{2*n-1}")
        no_value = fields.get(f"macro_4_checkbox_{2*n}")
        answer = _yes_no(yes_value, no_value)
        answer_text = str(answer or "").strip()
        detail_key = "elaborate" if n == 1 else f"elaborate_{n}"
        detail_value = str(fields.get(detail_key) or "").strip()
        general_rows.append([
            question,
            "✓" if answer_text.casefold() == "yes" else "",
            "✓" if answer_text.casefold() == "no" else "",
            detail_value if answer_text.casefold() == "yes" and detail_value else "—",
        ])
    story.extend(macro_section(styles, "General", macro_table(
        ["Please answer all questions", "Yes", "No", "If YES, please elaborate"], general_rows,
        [CONTENT_COL*.66, CONTENT_COL*.09, CONTENT_COL*.09, CONTENT_COL*.16],
    ), logo="others.png"))
    availability_prompt = Paragraph(
        "By which date would you be available to take up this new appointment?",
        styles["muted"],
    )
    availability_table = macro_table(
        ["Availability Date", "Expected Salary", "Expected Benefits"],
        [[fields.get("lastsalary"), fields.get("lastsalary_2"), (fields.get("expectedsalary") or fields.get("expected_benefits") or fields.get("expectedbenefits"))]],
        [CONTENT_COL*.34, CONTENT_COL*.33, CONTENT_COL*.33],
    )
    availability_note = Paragraph(
        "Note: Applicant may be required to show his Latest payslip.",
        styles["muted"],
    )
    story.extend(macro_section(styles, "Availability", availability_prompt, availability_table,
        availability_note, logo="interview.png"))
    ref_rows = [[Paragraph(x, styles["table_head"]) for x in
                 ["Name of Referee", "Occupation", "Name of Company", "Telephone (H/P)", "Telephone (O)"]]]
    for suffix in ("", "_2"):
        ref_rows.append([
            Paragraph(_escape(fields.get("ref1name" + suffix) or "—"), styles["value"]),
            Paragraph(_escape(fields.get("ref1pos" + suffix) or "—"), styles["value"]),
            Paragraph(_escape(fields.get("ref1com" + suffix) or "—"), styles["value"]),
            Paragraph(_escape(fields.get("ref1phn" + suffix) or "—"), styles["value"]),
            Paragraph("—", styles["value"]),
        ])
    ref_table = Table(ref_rows, colWidths=[28*mm, 22*mm, 32*mm, 25*mm, 25*mm], repeatRows=1)
    ref_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, LINE), ("BACKGROUND", (0, 0), (-1, 0), TEAL),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.extend(macro_section(styles, "References Details", ref_table,
        Paragraph("* Referees stated herein must not be a relative or friend of the applicant.", styles["muted"]),
        _field_grid(styles, [("Reference 1 Email Address", fields.get("ref1email")),
                            ("Reference 2 Email Address", fields.get("ref1email_2"))], 2),
        logo="reference-details.png"))
    # MacroKiosk only: applicant signature is saved as an image data URI.
    macro_section4 = macro_saved.get("macro_section_4", {}) if isinstance(macro_saved.get("macro_section_4"), dict) else {}
    macro_declaration_signature_value = (
        macro_section4.get("macro_declaration_signature")
        or fields.get("macro_declaration_signature")
        or ""
    )
    macro_declaration_signature = _macro_signature_flowable(
        styles, macro_declaration_signature_value,
        max_width=48 * mm, max_height=18 * mm,
    )
    if not macro_declaration_signature:
        declaration_upload = _first_file(
            files, "macro_declaration_signature", "macro_doc_4_1", "applicant_signature"
        )
        macro_declaration_signature = (
            _file_flowable(styles, declaration_upload, max_width=48 * mm, max_height=18 * mm)
            if declaration_upload else Paragraph("&nbsp;", styles["value"])
        )
    declaration_signature_cell = Table(
        [[macro_declaration_signature], [Paragraph("<b>Signature of Applicant</b>", styles["label"])]],
        colWidths=[CONTENT_COL * .62],
    )
    declaration_signature_cell.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
    ]))
    declaration_footer = Table(
        [[declaration_signature_cell,
          _field(styles, "Date", fields.get("dateapplied") or fields.get("date"))]],
        colWidths=[CONTENT_COL * .62, CONTENT_COL * .38],
    )
    declaration_footer.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    story.extend(macro_section(styles, "Applicant Declaration",
        Paragraph("The particulars which I have stated are true and correct to the best of my knowledge and made on my own behalf. Any false or inaccurate information given will render any subsequent employment contract null and void.", styles["body"]),
        declaration_footer,
        logo="contract.png",
    ))
    # MacroKiosk-only consent forms. Keep the source wording intact and
    # populate only the candidate/company/signature/date fields from submitted data.
    macro_candidate_name = (
        fields.get("macro_5_yourname")
        or fields.get("macro_5_name")
        or fields.get("macro_7_name")
        or fields.get("name")
        or candidate_name
        or ""
    )
    macro_candidate_nric = (
        fields.get("macro_5_nric")
        or fields.get("macro_7_nric")
        or fields.get("nric")
        or fields.get("passportnumber")
        or ""
    )
    macro_company_name = (
        fields.get("macro_5_company")
        or fields.get("macro_5_company_name")
        or fields.get("company_name")
        or fields.get("company")
        or ""
    )
    macro_consent_date = (
        fields.get("macro_5_date")
        or fields.get("macro_7_date")
        or fields.get("dateapplied")
        or fields.get("date")
        or ""
    )

    def macro_consent_value(value):
        return xml_escape(str(value).strip()) if value is not None and str(value).strip() else ""

    consent_title_style = ParagraphStyle(
        "MacroCorporateConsentTitle", parent=styles["body"],
        fontName="Helvetica-Bold", fontSize=10, leading=12,
        alignment=TA_CENTER, textColor=colors.black, spaceAfter=3,
    )
    consent_subtitle_style = ParagraphStyle(
        "MacroCorporateConsentSubtitle", parent=styles["body"],
        fontSize=8, leading=10, alignment=TA_CENTER,
        textColor=colors.black, spaceAfter=8,
    )
    consent_body_style = ParagraphStyle(
        "MacroCorporateConsentBody", parent=styles["body"],
        fontSize=7.6, leading=9.3, textColor=colors.black,
        spaceAfter=5,
    )
    consent_section_style = ParagraphStyle(
        "MacroCorporateConsentSection", parent=styles["body"],
        fontName="Helvetica-Bold", fontSize=8, leading=10,
        textColor=colors.black, spaceBefore=2, spaceAfter=3,
    )
    consent_footer_style = ParagraphStyle(
        "MacroCorporateConsentFooter", parent=styles["body"],
        fontSize=8, leading=10, textColor=colors.black,
    )

    # 1) Corporate Background Screening Consent Form (reference PDF 1).
    story.append(PageBreak())
    venovox_logo = _macro_venovox_logo()
    if venovox_logo:
        story.append(venovox_logo)
    story.append(Paragraph("CORPORATE BACKGROUND SCREENING CONSENT FORM", consent_title_style))
    story.append(Paragraph(
        "Personal Data Protection Act 2010 (\"PDPA 2010\"),<br/>"
        "Credit Reporting Agencies Act 2010, Central Bank of Malaysia Act 2009",
        consent_subtitle_style,
    ))
    story.append(Paragraph(
        f'I, <b>{macro_consent_value(macro_candidate_name)}</b>'
        f'{(" / " + macro_consent_value(macro_candidate_nric)) if macro_candidate_nric else ""} '
        '(\"Candidate\"), hereby grant informed consent to '
        f'<b>{macro_consent_value(macro_company_name)}</b> '
        '(\"<b>Data Controller</b>\") and the appointed screening business partner, '
        'VENOVOX SDN BHD (operating in Malaysia, Singapore, and the UK) '
        '(\"<b>Data Processor</b>\"), to conduct background screening as part of the '
        'recruitment selection/HR policy requirement in assessing my suitability '
        'for selection on the position applied or continuance of my employment.',
        consent_body_style,
    ))
    story.append(Paragraph("<u>AUTHORISATION FOR CORPORATE BACKGROUND CHECK</u>", consent_section_style))
    story.append(Paragraph(
        "I have read the Personal Data Protection Notice of the Data Controller and the Data Processor. "
        "I explicitly consent to the collection, use and processing of all my personal data and sensitive "
        "personal data according to the Personal Data Protection Notice of the Data Controller and the "
        "Data Processor. I hereby authorise the Data Controller to release to the Data Processor any and "
        "all my personal data, and information concerning my employment or application to seek verification "
        "on certain functions to agencies and legal entities. I give my consent to the Data Controller and "
        "Data Processor to conduct credit checks on me.",
        consent_body_style,
    ))
    story.append(Paragraph(
        "I explicitly authorise the relevant agencies and legal entities to disclose to the Data Controller, "
        "Data Processor and their respective agents all information about or concerning me, including but "
        "not limited to the Data Processor's affiliate companies, my previous or present employers, "
        "educational institutions, referees, regulatory and governmental authorities, third-party service "
        "providers / verification partners / private and public sector repositories of information / credit "
        "bureaus and any other person, organisation or agency possessing relevant information about me "
        "within their knowledge or record, and I agree that all such parties shall be released from and held "
        "harmless against any liability arising from the disclosure or release of any information that is "
        "within their knowledge or records.",
        consent_body_style,
    ))
    story.append(Paragraph("<u>CONSENT TO SCREENING</u>", consent_section_style))
    story.append(Paragraph(
        "I understand that an investigative report may be generated on me. I agree that the Data Controller "
        "and the Data Processor and their respective employees and agents shall be released from and held "
        "harmless against any liability arising from the processing and the use of any personal data received "
        "from such parties in making an employment decision regarding me. I understand that the Data "
        "Controller may rely on this authorisation to order additional background reports, including "
        "investigative consumer reports, during my employment without asking me further for my authorisation "
        "as allowed by law.",
        consent_body_style,
    ))
    story.append(Paragraph(
        "I further acknowledge that any verification, screening or investigative report conducted by the "
        "Data Processor is based on information provided by me and/or obtained from third parties. I agree "
        "that the Data Processor and its employees and agents shall be released from and held harmless against "
        "any liability arising from the results of such screening or report and acknowledge that the "
        "reliability, accuracy and completeness of any report depend on the veracity and completeness of the "
        "information provided by me.",
        consent_body_style,
    ))
    story.append(Paragraph(
        "I agree that a copy of this form shall be treated as valid and enforceable as the original. I certify "
        "that all the personal information I provided is true and correct. I understand that misrepresentation "
        "or omission will constitute sufficient ground for rejection or for subsequent dismissal if I am hired.",
        consent_body_style,
    ))
    story.append(Paragraph("<u>ACKNOWLEDGEMENT AND RELEASE</u>", consent_section_style))
    story.append(Paragraph(
        "I hereby provide my consent to the processing of my personal data according to the Personal Data "
        "Protection Notice of the Data Controller and the Data Processor, as well as in the manner as may be "
        "further described in this Consent Form, freely, voluntarily, and on an informed basis.",
        consent_body_style,
    ))

    macro_section5 = macro_saved.get("macro_section_5", {}) if isinstance(macro_saved.get("macro_section_5"), dict) else {}
    macro_background_signature_value = (
        macro_section5.get("macro_background_signature")
        or fields.get("macro_background_signature")
        or ""
    )
    macro_background_signature = _macro_signature_flowable(
        styles, macro_background_signature_value,
        max_width=48 * mm, max_height=18 * mm,
    )
    macro_signature_upload = _first_file(
        files, "pdpa_signature", "macro_doc_5_1", "applicant_signature",
        "signature_of_applicant", "declaration_signature", "consent_signature",
    )
    if not macro_signature_upload:
        macro_signature_upload = next((
            uploaded for key, uploaded in files.items()
            if uploaded and any(token in str(key).casefold() for token in ("signature", "signatory", "pdpa"))
        ), None)
    macro_signature_flowable = (
        macro_background_signature
        or (_file_flowable(styles, macro_signature_upload, max_width=48 * mm, max_height=18 * mm)
            if macro_signature_upload else None)
        or Paragraph("&nbsp;", consent_footer_style)
    )
    macro_signature_cell = Table(
        [
            [macro_signature_flowable],
            [Paragraph("<b>Candidate's Signature</b>", consent_footer_style)],
        ],
        colWidths=[CONTENT_COL * 0.62],
    )
    macro_signature_cell.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
    ]))
    signature_footer = Table(
        [
            [macro_signature_cell, Paragraph(
                f"<b>Date: {macro_consent_value(macro_consent_date)}</b>", consent_footer_style
            )],
            [Paragraph(
                f"<b>Candidate's Name: {macro_consent_value(macro_candidate_name)}</b>",
                consent_footer_style,
            ), ""],
            [Paragraph(
                f"<b>Candidate's NRIC / PASSPORT NO: {macro_consent_value(macro_candidate_nric)}</b>",
                consent_footer_style,
            ), ""],
        ],
        colWidths=[CONTENT_COL * 0.62, CONTENT_COL * 0.38],
    )
    signature_footer.setStyle(TableStyle([
        ("SPAN", (0, 1), (1, 1)),
        ("SPAN", (0, 2), (1, 2)),
        ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(signature_footer)

    # MacroKiosk only: place General Assignment on its own page immediately
    # after the Corporate Background Screening Consent Form.
    story.append(PageBreak())
    assignment_text = str(fields.get("macro_6_text_1") or "").strip()
    assignment_style = ParagraphStyle(
        "MacroGeneralAssignmentResponse", parent=styles["value"],
        fontName="Helvetica", fontSize=9.5, leading=15,
        alignment=TA_LEFT, textColor=INK,
        spaceAfter=9, wordWrap="LTR",
    )
    # Keep candidate-entered paragraphs separate and readable in the PDF.
    assignment_paragraphs = []
    if assignment_text:
        normalized_assignment = assignment_text.replace("\r\n", "\n").replace("\r", "\n")
        for paragraph_text in re.split(r"\n\s*\n+", normalized_assignment):
            paragraph_text = paragraph_text.strip()
            if paragraph_text:
                assignment_paragraphs.append(Paragraph(
                    _escape(paragraph_text).replace("\n", "<br/>"),
                    assignment_style,
                ))
    else:
        assignment_paragraphs.append(Paragraph("—", assignment_style))

    story.append(KeepTogether(macro_section(styles, "General Assignment",
        Paragraph("If you are selected for the applied position, please share with us on what you can contribute to MACROKIOSK.", styles["body"]),
        *assignment_paragraphs,
        logo="writing.png",
    )))
    # Keep the HR Personal Data Consent (PDPA) on the following page as usual.
    story.append(PageBreak())
    # 2) MACROKIOSK Personal Data Consent for Job Applicants (reference PDF 2).
    pdpa_title_style = ParagraphStyle(
        "MacroApplicantPDPAHeading", parent=styles["body"],
        fontName="Helvetica-Bold", fontSize=10, leading=12,
        alignment=TA_CENTER, textColor=colors.black, spaceAfter=8,
    )
    pdpa_body_style = ParagraphStyle(
        "MacroApplicantPDPAContent", parent=styles["body"],
        fontSize=8.4, leading=11, textColor=colors.black, spaceAfter=8,
    )
    pdpa_footer_style = ParagraphStyle(
        "MacroApplicantPDPAFooter", parent=styles["body"],
        fontSize=8.5, leading=12, textColor=colors.black, spaceAfter=3,
    )
    story.append(Paragraph("Confidential", ParagraphStyle(
        "MacroApplicantPDPAConfidential", parent=pdpa_body_style,
        alignment=TA_RIGHT, fontSize=7.5, spaceAfter=5,
    )))
    story.append(Paragraph(
        "MACROKIOSK Personal Data Consent for Job Applicants", pdpa_title_style
    ))
    pdpa_paragraphs = [
        "The information you provide in your curriculum vitae and such other information, whether verbal or otherwise, provided by you to MACROKIOSK, will be used and processed by or on behalf of MACROKIOSK for purposes related to your registration of interest in current or future employment with MACROKIOSK and for the processing of your application for employment.",
        "We will collect and use the personal data that you have supplied to facilitate the processing of your application for employment purposes. We will use personal information such as telephone number and or email address to contact you on job opportunities. Please note that the information you provide may be used by a third party to enable us to process your application. These third parties are to carry out some of the processing and administrative functions for MACROKIOSK and would take care to maintain the appropriate levels or security and confidentiality and only use the information as instructed by MACROKIOSK.",
        "The personal data held by MACROKIOSK relating to the applicants will be kept strictly confidential. MACROKIOSK may collect information through other sources for processing and evaluating your application for employment. If your application is successful, the information will be used in the administration of your employment.",
        "As part of assessing your suitability to work with MACROKIOSK, we may use your information to conduct reference checks in accordance with MACROKIOSK HR Policy. If necessary, MACROKIOSK may provide your personal data to Ministries, public agencies, statutory boards or other similar organisations for evaluating your application.",
        "If your application is unsuccessful, MACROKIOSK may retain and use the information which you provided for 2 years (or such longer period as required by law) from the receipt of your curriculum vitae to deal with any matter which may arise in connection with your application, for purposes of contacting you in connection with ongoing recruitment opportunities, as well as for data analysis and business purposes.",
        "By giving your consent, you agree to your data being used in conjunction with the recruitment and employment purposes. If you have any enquiries, please email to hr@macrokiosk.com.",
    ]
    for pdpa_paragraph in pdpa_paragraphs:
        story.append(Paragraph(pdpa_paragraph, pdpa_body_style))
    story.append(Spacer(1, 5 * mm))
    story.append(Paragraph("I have read and consent to the above.", pdpa_footer_style))
    story.append(Spacer(1, 5 * mm))
    if macro_signature_flowable:
        story.append(macro_signature_flowable)
    story.append(Paragraph("________________________", pdpa_footer_style))
    story.append(Spacer(1, 2 * mm))
    pdpa_values = Table(
        [
            [Paragraph(f"<b>Name: {macro_consent_value(fields.get('macro_7_name') or macro_candidate_name)}</b>", pdpa_footer_style)],
            [Paragraph(f"<b>NRIC /ID No.: {macro_consent_value(fields.get('macro_7_nric') or macro_candidate_nric)}</b>", pdpa_footer_style)],
            [Paragraph(f"<b>Date: {macro_consent_value(fields.get('macro_7_date') or macro_consent_date)}</b>", pdpa_footer_style)],
        ],
        colWidths=[CONTENT_COL],
    )
    pdpa_values.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    story.append(pdpa_values)

    if _hr_view(ctx):
        # MacroKiosk HR-only fields from the HTML "OFFICE USE ONLY" panel.
        office_heading_style = ParagraphStyle(
            "MacroOfficeHeading", parent=styles["section"],
            fontName="Helvetica-Bold", fontSize=11, leading=14,
        )
        story.append(PageBreak())
        story.append(Paragraph("OFFICE USE ONLY", office_heading_style))
        story.append(Spacer(1, 4))

        # The outer office box is 164 mm wide with 6 mm padding on each side;
        # nested content must therefore be 152 mm wide to keep every border aligned.
        office_content_width = INNER_WIDTH - 12 * mm

        office_label_style = ParagraphStyle(
            "MacroOfficeLabel", parent=styles["label"], fontSize=6.8, leading=8.2,
            spaceAfter=0,
        )
        office_value_style = ParagraphStyle(
            "MacroOfficeValue", parent=styles["value"], fontSize=8.5, leading=10.5,
        )

        def office_subheading(label):
            icon_by_heading = {
                "PERSONAL PARTICULARS": "personal-details.png",
                "FAMILY INFORMATION (PARENTS, BROTHERS, SISTERS, SPOUSE, CHILDREN)": "family.png",
                "INTERVIEW ASSESSMENT": "interview.png",
                "1ST INTERVIEW": "interview.png",
                "2ND INTERVIEW": "interview.png",
                "REFERENCE CHECK": "reference-details.png",
                "APPOINTMENT": "contract.png",
            }
            heading_icon = _static_image(icon_by_heading.get(label), 13 * mm, 13 * mm)
            heading_banner = _banner(styles, label, width=INNER_WIDTH - (15 * mm if heading_icon else 0))
            if heading_icon:
                heading_row = Table([[heading_icon, heading_banner]], colWidths=[15 * mm, INNER_WIDTH - 15 * mm])
                heading_row.setStyle(TableStyle([
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ]))
            else:
                heading_row = _banner(styles, label, width=INNER_WIDTH)
            heading_row.keepWithNext = True
            return heading_row

        def office_grid(items, columns=2, row_height=11 * mm):
            """Medium-size Office Use Only grid; content and field mapping are unchanged."""
            if not items:
                return Spacer(1, 1)
            col_width = office_content_width / columns
            cells = [
                Paragraph(
                    f'<font name="Helvetica-Bold" size="7.8" color="#0b7a75">{_escape(label).upper()}</font><br/>{_escape(value)}',
                    office_value_style,
                )
                for label, value in items
            ]
            while len(cells) % columns:
                cells.append(_empty())
            rows = [cells[index:index + columns] for index in range(0, len(cells), columns)]
            grid = Table(
                rows,
                colWidths=[col_width] * columns,
                rowHeights=[row_height] * len(rows),
                splitByRow=1,
            )
            grid.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("BOX", (0, 0), (-1, -1), 0.4, LINE),
                ("INNERGRID", (0, 0), (-1, -1), 0.35, LINE),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]))
            return grid

        def office_box(flowable):
            boxed = Table([[flowable]], colWidths=[INNER_WIDTH], splitByRow=1)
            boxed.setStyle(TableStyle([
                ("BOX", (0, 0), (-1, -1), 0.5, LINE),
                ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]))
            return boxed

        # Personal Particulars and Family Information are candidate sections,
        # not part of MacroKiosk Office Use Only. Keep the remaining HR sections.

        interview_heading = office_subheading("INTERVIEW ASSESSMENT")
        rating_scale = ["Poor", "Below Average", "Average", "Good", "Excellent"]
        interview_rows = [[Paragraph(x, styles["label"]) for x in ["Criteria", *rating_scale, "Remarks"]]]
        criteria = ["General Appearance & Impression", "Personality & Attitude",
                    "Language Proficiency", "Qualifications", "Working Experience",
                    "Overall Assessment"]
        for i, criterion in enumerate(criteria, 1):
            selected = str(fields.get(f"office_interview_{i}_rating") or "").strip().casefold()
            interview_rows.append([
                Paragraph(f"{i}. {_escape(criterion)}", styles["value"]),
                *[Paragraph("✓" if selected == rating.casefold() else "", styles["value"]) for rating in rating_scale],
                Paragraph(_escape(fields.get(f"office_interview_{i}_remarks") or "—"), styles["value"]),
            ])
        # Total width is exactly the 152 mm inner content width, so the grid
        # aligns with the surrounding Office Use Only card border.
        # Fill the first Office Use Only page vertically. Keep the header compact
        # and give each assessment criterion a taller row without changing content.
        interview_row_heights = [9 * mm] + [36 * mm] * (len(interview_rows) - 1)
        interview_table = Table(interview_rows, colWidths=[36*mm, 14*mm, 14*mm, 14*mm, 14*mm, 14*mm, 46*mm],
                                rowHeights=interview_row_heights, repeatRows=1, splitByRow=1)
        interview_table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.4, LINE),
            ("BACKGROUND", (0, 0), (-1, 0), HEADER_BG),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 2),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("ALIGN", (1, 0), (5, -1), "CENTER"),
        ]))
        story.append(KeepTogether([interview_heading, office_box(interview_table)]))
        # Page 7: keep the remaining Office Use Only sections together as a
        # continuous block.  Only the page boundary between the two office pages
        # is explicit; individual tables are never given their own page.
        story.append(PageBreak())

        first_interview_heading = office_subheading("1ST INTERVIEW")
        first_interview_box = office_box(office_grid([
            ("Interviewed By", fields.get("office_first_interviewed_by")),
            ("Comments", fields.get("office_first_comments")),
            ("Result", fields.get("office_first_result")),
        ], 2, row_height=14 * mm))
        story.append(KeepTogether([first_interview_heading, first_interview_box]))
        story.append(Spacer(1, 4 * mm))

        second_interview_heading = office_subheading("2ND INTERVIEW")
        second_interview_box = office_box(office_grid([
            ("Interviewed By", fields.get("office_second_interviewed_by")),
            ("Comments", fields.get("office_second_comments")),
            ("Result", fields.get("office_second_result")),
        ], 2, row_height=14 * mm))
        story.append(KeepTogether([second_interview_heading, second_interview_box]))
        story.append(Spacer(1, 4 * mm))

        reference_heading = office_subheading("REFERENCE CHECK")
        reference_box = office_box(office_grid([
            ("Spoken to By", fields.get("office_reference_spoken_to")),
            ("Company", fields.get("office_reference_company")),
            ("Relationship", fields.get("office_reference_relationship")),
            ("Date", fields.get("office_reference_date")),
            ("Verbal Police Vetting", fields.get("office_verbal_police_vetting")),
            ("Comments", fields.get("office_reference_comments")),
            ("Conducted By", fields.get("office_vetting_conducted_by")),
            ("Date", fields.get("office_vetting_date")),
        ], 2, row_height=14 * mm))
        story.append(KeepTogether([reference_heading, reference_box]))
        story.append(Spacer(1, 4 * mm))

        appointment_heading = office_subheading("APPOINTMENT")
        appointment_table = office_box(office_grid([
            ("Date of Commencement", fields.get("office_appointment_start_date")),
            ("Company", fields.get("office_appointment_company")),
            ("Department", fields.get("office_appointment_department")),
            ("Designation", fields.get("office_appointment_designation")),
            ("Grade", fields.get("office_appointment_grade")),
            ("Basic Salary", fields.get("office_appointment_salary")),
            ("Other Benefits / Allowance", fields.get("office_appointment_benefits")),
            ("Approved By", fields.get("office_approved_by")),
            ("Affirmed By", fields.get("office_affirmed_by")),
            ("HOC / HOD / CEO / COO", fields.get("office_executive_approval")),
            ("Human Capital Department", fields.get("office_human_capital")),
        ], 2, row_height=14 * mm))
        story.append(KeepTogether([appointment_heading, appointment_table]))

    return story