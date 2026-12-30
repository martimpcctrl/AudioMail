"""Acha boletos no texto de um e-mail ou PDF: linha digitável, valor e vencimento. Sem interface.

Só vale a linha que passa nos dígitos verificadores, então um número qualquer com 47
algarismos (ou uma linha copiada com erro) não vira boleto.
"""
import datetime
import re

import i18n

BANKS = {"001": "Banco do Brasil", "033": "Santander", "041": "Banrisul", "070": "BRB", "077": "Banco Inter",
         "085": "Ailos", "104": "Caixa", "136": "Unicred", "208": "BTG Pactual", "212": "Banco Original",
         "237": "Bradesco", "260": "Nubank", "290": "PagBank", "323": "Mercado Pago", "336": "C6 Bank",
         "341": "Itaú", "380": "PicPay", "422": "Safra", "461": "Asaas", "633": "Rendimento",
         "655": "Votorantim", "707": "Daycoval", "748": "Sicredi", "756": "Sicoob"}
SEGMENTS = {"1": "Prefeitura", "2": "Água e saneamento", "3": "Energia elétrica ou gás",
            "4": "Telefone ou internet", "5": "Órgão do governo", "6": "Carnê ou empresa", "7": "Multa de trânsito"}
_OLD_BASE = datetime.date(1997, 10, 7)
_NEW_BASE = datetime.date(2025, 2, 22)      # o fator de vencimento recomeçou em 1000 neste dia
_RUN = re.compile(r"\d(?:[\s.\-]{0,4}\d){43,}")
_DUE = re.compile(r"(?i)(?:vencimento|vence(?:r[áa])?(?: em| dia)?|v[áa]lido at[ée]|pagar at[ée]|pag[áa]vel at[ée])"
                  r"[^\d]{0,60}(\d{2})[/.-](\d{2})[/.-](\d{4})")


def mod10(digits):
    total, weight = 0, 2
    for ch in reversed(digits):
        n = int(ch) * weight
        total += n // 10 + n % 10
        weight = 3 - weight
    return (10 - total % 10) % 10


def _mod11_rest(digits):
    total, weight = 0, 2
    for ch in reversed(digits):
        total += int(ch) * weight
        weight = 2 if weight == 9 else weight + 1
    return total % 11


def _mod11_bank(digits):
    dv = 11 - _mod11_rest(digits)
    return 1 if dv in (0, 10, 11) else dv


def _mod11_tax(digits):
    rest = _mod11_rest(digits)
    return 0 if rest in (0, 1) else 1 if rest == 10 else 11 - rest


def due_from_factor(factor, today=None):
    """Data do fator de vencimento. O mesmo número vale para duas datas desde 2025: fica
    a mais perto de hoje."""
    if not factor:
        return None
    today = today or datetime.date.today()
    options = [_OLD_BASE + datetime.timedelta(days=factor)]
    if factor >= 1000:
        options.append(_NEW_BASE + datetime.timedelta(days=factor - 1000))
    return min(options, key=lambda d: abs((d - today).days))


def parse_bank(d, today=None):
    """Boleto de banco (47 algarismos), ou None se os dígitos não conferem."""
    if len(d) != 47 or d[0] == "8":
        return None
    if any(mod10(d[a:b]) != int(d[b]) for a, b in ((0, 9), (10, 20), (21, 31))):
        return None
    without = d[0:4] + d[33:47] + d[4:9] + d[10:20] + d[21:31]
    if _mod11_bank(without) != int(d[32]):
        return None
    return {"kind": "bank", "digits": d, "issuer": BANKS.get(d[:3], i18n.tr("Banco %s") % d[:3]),
            "cents": int(d[37:47]) or None, "due": due_from_factor(int(d[33:37]), today),
            "line": "%s.%s %s.%s %s.%s %s %s" % (d[0:5], d[5:10], d[10:15], d[15:21], d[21:26],
                                                 d[26:32], d[32], d[33:47])}


def parse_tax(d):
    """Conta de consumo ou imposto (48 algarismos, começa com 8), ou None."""
    if len(d) != 48 or d[0] != "8" or d[2] not in "6789":
        return None
    dv = mod10 if d[2] in "67" else _mod11_tax
    blocks = [d[i:i + 12] for i in range(0, 48, 12)]
    if any(dv(b[:11]) != int(b[11]) for b in blocks):
        return None
    code = "".join(b[:11] for b in blocks)
    if dv(code[:3] + code[4:]) != int(code[3]):
        return None
    return {"kind": "tax", "digits": d, "issuer": i18n.tr(SEGMENTS.get(d[1], "Conta ou imposto")),
            "cents": (int(code[4:15]) or None) if d[2] in "68" else None, "due": None,
            "line": " ".join("%s-%s" % (b[:11], b[11]) for b in blocks)}


def find(text, today=None):
    """Os boletos do texto, sem repetir, na ordem em que aparecem."""
    text = text or ""
    found, seen = [], set()
    for run in _RUN.finditer(text):
        groups = [(m.start(), m.group()) for m in re.finditer(r"\d+", run.group())]
        i = 0
        while i < len(groups):
            digits, used = "", 0
            for j in range(i, len(groups)):
                digits += groups[j][1]
                if len(digits) >= 47:
                    used = j
                    break
            hit = parse_bank(digits, today) or parse_tax(digits)
            if hit is None and len(digits) == 47 and used + 1 < len(groups):
                hit = parse_tax(digits + groups[used + 1][1])
                used += 1
            if hit is None:
                i += 1
                continue
            if hit["digits"] not in seen:
                seen.add(hit["digits"])
                found.append(hit)
            i = used + 1
    if len(found) == 1 and found[0]["due"] is None:
        # as contas de consumo não trazem o vencimento na linha: procura no texto
        dates = set()
        for m in _DUE.finditer(text):
            try:
                dates.add(datetime.date(int(m.group(3)), int(m.group(2)), int(m.group(1))))
            except ValueError:
                pass
        if len(dates) == 1:
            found[0]["due"] = dates.pop()
    return found


def money(cents):
    if cents is None:
        return i18n.tr("não informado")
    text = "{:,.2f}".format(cents / 100).replace(",", "x").replace(".", ",").replace("x", ".")
    return "R$ " + text


def due_text(due, today=None):
    if due is None:
        return i18n.tr("não informado")
    days = (due - (today or datetime.date.today())).days
    text = due.strftime("%d/%m/%Y")
    if days < 0:
        return i18n.tr("%s (vencido)") % text
    if days == 0:
        return i18n.tr("%s (hoje)") % text
    return text


def describe(b, today=None):
    return "\n".join([i18n.tr("Boleto: %s") % b["issuer"], i18n.tr("Valor: %s") % money(b["cents"]),
                      i18n.tr("Vencimento: %s") % due_text(b["due"], today),
                      i18n.tr("Linha digitável: %s") % b["line"]])


def reminder_start(due, now=None):
    """Sugestão para o lembrete: às 9 da véspera; se já passou, às 9 do dia; senão, daqui a 1 hora."""
    now = now or datetime.datetime.now()
    if due:
        for day in (due - datetime.timedelta(days=1), due):
            moment = datetime.datetime.combine(day, datetime.time(9))
            if moment > now:
                return moment
    return (now + datetime.timedelta(hours=1)).replace(second=0, microsecond=0)
