"""Sinais de golpe num e-mail: nome de empresa conhecida com endereço de outra, link que
mostra um site e abre outro. Sem interface e sem rede.

São avisos, não certezas: a frase sempre diz o que foi visto, para a pessoa decidir.
"""
import ipaddress
import re
import unicodedata
from email.utils import parseaddr
from urllib.parse import parse_qs, urlparse

import i18n
import message_text as mt

# nomes como aparecem no remetente (sem acento, minúsculos) -> domínios que são mesmo da empresa
BRANDS = [
    ("Banco do Brasil", ("banco do brasil", "bancodobrasil"), ("bb.com.br", "bancodobrasil.com.br")),
    ("Bradesco", ("bradesco",), ("bradesco.com.br", "bradesco.com", "bradescoseguros.com.br",
                                 "bradescocartoes.com.br", "bradescard.com.br", "banco.bradesco")),
    ("Itaú", ("itau", "banco itau", "itau unibanco", "itaucard"),
     ("itau.com.br", "itau.com", "itau-unibanco.com.br", "itaucard.com.br", "itaucultural.org.br",
      "itaubba.com.br")),
    ("Caixa", ("caixa economica", "caixa economica federal", "caixa federal", "caixa tem"),
     ("caixa.gov.br", "caixaseguradora.com.br", "caixavidaeprevidencia.com.br")),
    ("Santander", ("banco santander", "santander"),
     ("santander.com.br", "santander.com", "santander.pt", "santander.es", "santander.co.uk")),
    ("Nubank", ("nubank",), ("nubank.com.br", "nu.com.br", "nu.com.mx", "nu.bank")),
    ("Banco Inter", ("banco inter",), ("bancointer.com.br", "inter.co")),
    ("Mercado Livre", ("mercado livre", "mercadolivre"),
     ("mercadolivre.com.br", "mercadolivre.com", "mercadolibre.com", "mercadopago.com",
      "mercadopago.com.br")),
    ("Mercado Pago", ("mercado pago", "mercadopago"),
     ("mercadopago.com", "mercadopago.com.br", "mercadolivre.com.br", "mercadolivre.com",
      "mercadolibre.com")),
    ("PicPay", ("picpay",), ("picpay.com", "picpay.com.br")),
    ("PagBank", ("pagseguro", "pagbank"),
     ("pagseguro.com.br", "pagseguro.com", "pagbank.com.br", "pagbank.com", "uol.com.br")),
    ("Correios", ("correios",), ("correios.com.br", "correios.gov.br")),
    ("Receita Federal", ("receita federal",), ("gov.br",)),
    ("Serasa", ("serasa", "serasa experian"),
     ("serasa.com.br", "serasaexperian.com.br", "experian.com", "serasaconsumidor.com.br")),
    ("PayPal", ("paypal",), ("paypal.com", "paypal.com.br", "paypal-communication.com")),
    ("Netflix", ("netflix",), ("netflix.com",)),
]

# serviços que as empresas de verdade usam para contar cliques: o texto diz "loja.com.br" e o
# link passa por eles. Avisar aqui seria alarme falso em quase toda newsletter.
TRACKERS = ("sendgrid.net", "list-manage.com", "mailchimp.com", "awstrack.me", "rdstation.com.br",
            "rdstation.com", "rds.land", "hubspotlinks.com", "hubspotemail.net", "hubspot.com",
            "mandrillapp.com", "sparkpostmail.com", "mailgun.org", "exacttarget.com", "sendibm1.com",
            "sendibt2.com", "sendinblue.com", "brevo.com", "klclick.com", "klclick1.com", "mjt.lu",
            "constantcontact.com", "rs6.net", "cmail19.com", "cmail20.com", "createsend.com",
            "substack.com", "doubleclick.net", "customeriomail.com", "salesforce.com", "bnc.lt",
            "app.link", "mlsend.com", "activehosted.com", "beehiiv.com")
_SECOND = {"com", "co", "gov", "org", "net", "edu", "jus", "leg", "mp", "ac", "gob", "ind", "blog",
           "art", "eco", "adv", "med", "eng", "mil", "tv", "app", "emp", "dev"}
_DOMAIN = re.compile(r"(?i)(?<![\w@.-])(?:https?://)?((?:[a-z0-9-]+\.)+[a-z]{2,24})(?![\w@-])")
_EMAIL = re.compile(r"(?i)[\w.+-]+@((?:[a-z0-9-]+\.)+[a-z]{2,24})")


def plain(text):
    """Sem acentos, minúsculo e com um espaço só (letras de enfeite viram as comuns)."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"\s+", " ", text).strip()


def site_of(host):
    """O domínio registrado: 'www.x.banco.com.br' -> 'banco.com.br'."""
    parts = (host or "").lower().strip(".").split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in _SECOND:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def belongs(host, domains):
    host = (host or "").lower().strip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


def sender_parts(sender):
    name, addr = parseaddr(sender or "")
    return name, addr.rsplit("@", 1)[-1].lower() if "@" in addr else "", addr


def brand_of(name):
    """A empresa que o nome do remetente diz ser, ou None."""
    name = " %s " % re.sub(r"[^a-z0-9]+", " ", plain(name))
    for brand, words, domains in BRANDS:
        if any(" %s " % w in name for w in words):
            return brand, domains
    return None


def sender_warning(sender):
    """A frase do aviso quando o nome do remetente não combina com o endereço, ou ''."""
    name, host, addr = sender_parts(sender)
    if not name or not host:
        return ""
    brand = brand_of(name)
    if brand and not belongs(host, brand[1]):
        return i18n.tr("O nome diz %s, mas o endereço é %s.") % (brand[0], addr)
    shown = _EMAIL.search(name)
    if shown and site_of(shown.group(1)) != site_of(host):
        return i18n.tr("O nome mostra o endereço %s, mas quem enviou foi %s.") % (shown.group(0), addr)
    return ""


def forged(sender, auth_results):
    """O servidor de e-mail conferiu e o endereço de uma empresa conhecida é falsificado?"""
    _, host, _ = sender_parts(sender)
    known = any(belongs(host, domains) for _, _, domains in BRANDS)
    return known and bool(re.search(r"(?i)\bdmarc\s*=\s*fail\b", auth_results or ""))


def real_target(url):
    """O destino de verdade de links embrulhados pelo Outlook ou pelo Google."""
    host = mt.domain_of(url)
    query = parse_qs(urlparse(url).query)
    key = None
    if host.endswith("safelinks.protection.outlook.com"):
        key = "url"
    elif host == "google.com" and urlparse(url).path == "/url":
        key = "q" if query.get("q") else "url"
    inner = (query.get(key) or [""])[0] if key else ""
    return inner if mt.is_safe_link(inner) else url


def _is_ip(host):
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def link_warning(text, url, sender_host=""):
    """O aviso de um link, ou ''. ``text`` é o que aparece; ``url``, para onde vai."""
    if not mt.is_safe_link(url):
        return ""
    target = mt.domain_of(real_target(url))
    if _is_ip(target):
        return i18n.tr("O link vai para um endereço só de números: %s.") % target
    text = re.sub(r"\s+", " ", text or "").strip()
    # só quando o texto É um endereço; uma frase que cita um site não promete ir para ele
    match = _DOMAIN.match(text)
    if not match or " " in text:
        return ""
    shown = match.group(1).lower()
    if site_of(shown) == site_of(target) or belongs(target, TRACKERS):
        return ""
    if sender_host and site_of(sender_host) == site_of(target) and not brand_of(site_of(shown).split(".")[0]):
        return ""       # o próprio remetente conta os cliques no site dele
    if any(belongs(shown, d) and belongs(target, d) for _, _, d in BRANDS):
        return ""       # dois sites da mesma empresa
    return i18n.tr("O link mostra %s, mas vai para %s.") % (shown, target)


def risky_links(links, sender=""):
    """{url: aviso} dos links suspeitos de uma mensagem."""
    host = sender_parts(sender)[1]
    out = {}
    for text, url in links or ():
        warning = link_warning(text, url, host)
        if warning:
            out[url] = warning
    return out


def check(full):
    """``(avisos, links_suspeitos)`` de uma mensagem aberta."""
    warnings = []
    sender = full.get("from", "")
    warning = sender_warning(sender)
    if warning:
        warnings.append(warning)
    elif forged(sender, full.get("auth_results", "")):
        warnings.append(i18n.tr("O servidor avisou que o endereço %s pode ser falsificado.")
                        % sender_parts(sender)[2])
    links = risky_links(full.get("links"), sender)
    unique = list(dict.fromkeys(links.values()))
    warnings.extend(unique[:3])
    if len(unique) > 3:
        warnings.append(i18n.tr("E mais %d links suspeitos.") % (len(unique) - 3))
    return warnings, links


def warning_line(warnings):
    return i18n.tr("Atenção, possível golpe.") + " " + " ".join(warnings) if warnings else ""
