"""Acha o código de verificação de um e-mail ("Seu código é 482913"). Sem interface."""
import re

FRESH_SECONDS = 10 * 60      # por quanto tempo o atalho copia o último código que chegou

# frases que só aparecem junto de código de verificação
_STRONG = re.compile(
    r"(?i)c[óo]digo (?:de |para )?(?:sua |seu |o |a )?(?:verifica\w+|seguran\w+|acesso|acessar|confirma\w+|"
    r"autentica\w+|login|entrar|ativa\w+|uso [úu]nico|inicio de sesi[óo]n|seguridad|acceso|activaci[óo]n|"
    r"un solo uso)"
    r"|(?:verification|security|confirmation|authentication|access|activation|login|log-in|sign-in|one-time)"
    r" (?:code|passcode|password|pin)|passcode|\botp\b|senha (?:tempor[áa]ria|de uso [úu]nico)|token de acesso")
# frases mais soltas: só valem com números, e nunca perto de cupom ou pedido
_WEAK = re.compile(
    r"(?i)(?:seu|o|este|esse|tu|su|el|this|your|the) (?:[\w-]+ ){0,2}(?:c[óo]digo|code)\b"
    r"|(?:use|digite|insira|informe|enter|ingresa|introduce) (?:o |the |el |este |this )?(?:c[óo]digo|code)\b"
    r"|c[óo]digo\s*:|\bcode\s*:")
_NOT = re.compile(r"(?i)cupo[mn]|desconto|descuento|coupon|promo|discount|frete|rastre|tracking|barras|pedido|"
                  r"produto|postal|\bcep\b|zip|c[óo]digo (?:do|da) (?:cliente|loja|banco|vaga|curso)|c[óo]digo civil")
_NUMBER = re.compile(r"(?<![\w.,/@:+-])(?:[A-Z]-)?(\d{4,8}|\d{3}[ -]\d{3}|\d{4} \d{4}|\d(?: \d){3,7})(?![\w/@-]|[.,:]\d)")
_MIXED = re.compile(r"(?<![\w.,/@-])(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])([A-Z0-9]{5,8})(?![\w/@-])")
_MONEY = re.compile(r"(?:R\$|US\$|\$|€)\s*$")


def _candidates(text, start, end, mixed):
    """Códigos num pedaço do texto: [(distância até o começo do pedaço, código)]."""
    piece = text[start:end]
    out = []
    for pattern in (_NUMBER, _MIXED) if mixed else (_NUMBER,):
        for m in pattern.finditer(piece):
            code = re.sub(r"[ -]", "", m.group(1))
            if _MONEY.search(piece[:m.start()]):
                continue
            if re.fullmatch(r"(?:19|20)\d\d", code) and not re.search(r"(?:[:é]|is|es)\s*$", piece[:m.start()]):
                continue     # um ano solto não é código
            out.append((m.start(), code))
    return sorted(out)


def find_code(subject, body=""):
    """O código de verificação, ou ''."""
    subject = subject or ""
    text = subject + "\n" + re.sub(r"\[link \d+\]", " ", (body or "")[:6000])
    for pattern, mixed in ((_STRONG, True), (_WEAK, False)):
        for m in pattern.finditer(text):
            around = text[max(0, m.start() - 60):m.end() + 60]
            if not mixed and _NOT.search(around):
                continue
            if mixed and re.search(r"(?i)cupo[mn]|coupon|desconto", around):
                continue
            after = _candidates(text, m.end(), m.end() + 220, mixed)
            if after:
                return after[0][1]
            before = _candidates(text, max(0, m.start() - 60), m.start(), mixed)
            if before:               # "482913 é o seu código de verificação"
                return before[-1][1]
    return ""


def spoken(code):
    """Com espaços, o leitor de tela fala um por um, e não 'quatrocentos e oitenta e dois mil'."""
    return " ".join(code)
