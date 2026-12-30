"""Feeds RSS e Atom: baixar, entender, achar o feed de um site e guardar os itens.

Sem janelas aqui (a parte da tela fica em feeds_ui.py), para dar para testar sem rede:
as funções que leem texto (``parse_feed``, ``discover_feed_links``, ``merge_items``...)
são puras. As assinaturas ficam na configuração (``feeds``: [{"url", "title"}]) e os
itens de cada feed num arquivo próprio, ``feeds.json``, na pasta de dados.
"""
import email.utils
import html
import json
import os
import re
import threading
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser

MAX_BYTES = 5 * 1024 * 1024      # um feed maior que isso não é feed
MAX_ITEMS = 200                   # itens guardados por feed (os mais antigos saem)
TIMEOUT = 20
CHECK_MINUTES = (15, 30, 60, 180, 0)   # 0 = não verificar sozinho


class FeedError(Exception):
    """Erro com uma frase pronta para a pessoa (em português; a tela traduz)."""


# ---------- baixar ----------

def fetch(url, user_agent="AudioMail", timeout=TIMEOUT, opener=urllib.request.urlopen):
    """``(bytes, endereço final)``. Só http e https, no máximo MAX_BYTES."""
    url = normalize_url(url)
    request = urllib.request.Request(url, headers={
        "User-Agent": user_agent,
        "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, text/html;q=0.8, */*;q=0.5",
    })
    try:
        with opener(request, timeout=timeout) as response:
            data = response.read(MAX_BYTES + 1)
            final = response.geturl() if hasattr(response, "geturl") else url
    except FeedError:
        raise
    except Exception as e:
        raise FeedError("Não consegui abrir o endereço: %s" % e)
    if len(data) > MAX_BYTES:
        raise FeedError("O endereço devolveu um arquivo grande demais para ser um feed.")
    return data, final or url


def normalize_url(url):
    url = (url or "").strip()
    if not url:
        raise FeedError("Digite o endereço do feed ou do site.")
    if url.lower().startswith("feed:"):
        url = url[5:].lstrip("/")
        if not re.match(r"^https?://", url, re.I):
            url = "https://" + url
    if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
        url = "https://" + url
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ("http", "https"):
        raise FeedError("Só dá para assinar endereços que começam com http ou https.")
    return url


# ---------- entender o feed ----------

def _local(tag):
    """Nome da etiqueta sem o espaço de nomes: '{http://www.w3.org/2005/Atom}entry' vira 'entry'."""
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _child(node, *names):
    for child in node:
        if _local(child.tag) in names:
            return child
    return None


def _text(node, *names):
    child = _child(node, *names)
    if child is None:
        return ""
    return "".join(child.itertext()).strip()


def _inner_xml(node):
    """O conteúdo como texto (HTML escapado no feed vira HTML; XHTML vira o próprio HTML)."""
    if node is None:
        return ""
    if len(node) and node.get("type", "").lower() == "xhtml":
        return "".join(ET.tostring(c, encoding="unicode") for c in node)
    return "".join(node.itertext()).strip()


def parse_date(text):
    """Data do feed (RFC 822 do RSS ou ISO 8601 do Atom) em 'AAAA-MM-DD HH:MM', na hora local."""
    text = (text or "").strip()
    if not text:
        return ""
    moment = None
    try:
        moment = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        moment = None
    if moment is None:
        iso = text.replace("Z", "+00:00")
        iso = re.sub(r"(\.\d+)", "", iso)
        try:
            moment = datetime.fromisoformat(iso)
        except ValueError:
            match = re.match(r"(\d{4})-(\d{2})-(\d{2})", text)
            if not match:
                return ""
            return "%s-%s-%s 00:00" % match.groups()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")


def parse_feed(data, base_url=""):
    """Entende RSS 2.0, RSS 1.0 (RDF) e Atom.

    Devolve {"title", "link", "items": [{"id", "title", "link", "date", "summary",
    "audio", "duration"}]}; ``summary`` é o HTML (ou texto) do item e ``audio``, o endereço do
    episódio nos podcasts. FeedError se não for um feed."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    # nada de DOCTYPE com entidades (o feed não precisa disso)
    if re.search(rb"<!ENTITY", data[:4096], re.I):
        raise FeedError("Este endereço não é um feed RSS ou Atom.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise FeedError("Este endereço não é um feed RSS ou Atom.")
    kind = _local(root.tag)
    feed = {"title": "", "link": "", "items": []}
    if kind == "rss" or kind == "rdf":
        channel = _child(root, "channel")
        if channel is None:
            raise FeedError("Este endereço não é um feed RSS ou Atom.")
        feed["title"] = _text(channel, "title")
        feed["link"] = _text(channel, "link")
        entries = [n for n in (channel if kind == "rss" else root) if _local(n.tag) == "item"]
        for node in entries:
            link = _text(node, "link")
            guid = _text(node, "guid")
            summary_node = _child(node, "encoded") if _child(node, "encoded") is not None else _child(node, "description")
            feed["items"].append({
                "id": guid or link or _text(node, "title"),
                "title": _text(node, "title"),
                "link": link or (guid if guid.startswith("http") else ""),
                "date": parse_date(_text(node, "pubdate", "date", "published", "updated")),
                "summary": _inner_xml(summary_node),
                "audio": _audio(node), "duration": parse_duration(_text(node, "duration")),
            })
    elif kind == "feed":
        feed["title"] = _text(root, "title")
        feed["link"] = _atom_link(root)
        for node in root:
            if _local(node.tag) != "entry":
                continue
            link = _atom_link(node)
            content = _child(node, "content")
            if content is None or not _inner_xml(content):
                content = _child(node, "summary")
            feed["items"].append({
                "id": _text(node, "id") or link or _text(node, "title"),
                "title": _text(node, "title"),
                "link": link,
                "date": parse_date(_text(node, "published", "updated")),
                "summary": _inner_xml(content),
                "audio": _audio(node), "duration": parse_duration(_text(node, "duration")),
            })
    else:
        raise FeedError("Este endereço não é um feed RSS ou Atom.")
    for item in feed["items"]:
        item["title"] = _clean_title(item["title"]) or "(sem título)"
        if item["link"] and base_url:
            item["link"] = urllib.parse.urljoin(base_url, item["link"])
        if item["audio"] and base_url:
            item["audio"] = urllib.parse.urljoin(base_url, item["audio"])
    if feed["link"] and base_url:
        feed["link"] = urllib.parse.urljoin(base_url, feed["link"])
    feed["title"] = _clean_title(feed["title"])
    return feed


_AUDIO_FILE = re.compile(r"\.(mp3|m4a|aac|ogg|opus|wav)(?:[?#]|$)", re.I)


def _audio(node):
    """O endereço do áudio do item: <enclosure> do RSS ou <link rel="enclosure"> do Atom."""
    for child in node:
        name = _local(child.tag)
        if name == "enclosure" or (name == "link" and (child.get("rel") or "").lower() == "enclosure"):
            url = (child.get("url") or child.get("href") or "").strip()
            if url and ((child.get("type") or "").lower().startswith("audio/") or _AUDIO_FILE.search(url)):
                return url
    return ""


def parse_duration(text):
    """Segundos de '1:02:03', '62:03' ou '3723'; 0 se não der para entender."""
    parts = (text or "").strip().split(".")[0].split(":")
    if not 1 <= len(parts) <= 3 or not all(p.isdigit() for p in parts):
        return 0
    total = 0
    for p in parts:
        total = total * 60 + int(p)
    return total


def _atom_link(node):
    fallback = ""
    for child in node:
        if _local(child.tag) != "link":
            continue
        rel = (child.get("rel") or "alternate").lower()
        if rel == "alternate":
            return child.get("href", "")
        fallback = fallback or child.get("href", "")
    return fallback


def _clean_title(text):
    text = html.unescape(re.sub(r"<[^>]+>", "", text or ""))
    return re.sub(r"\s+", " ", text).strip()


# ---------- achar o feed numa página ----------

class _LinkFinder(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "link":
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        rel = a.get("rel", "").lower().split()
        kind = a.get("type", "").lower()
        if "alternate" in rel and kind in ("application/rss+xml", "application/atom+xml", "application/rdf+xml") and a.get("href"):
            self.found.append((a.get("title", ""), a["href"]))


def discover_feed_links(page_html, base_url):
    """Os feeds que a página anuncia (<link rel="alternate" type="application/rss+xml">): [(título, url)]."""
    finder = _LinkFinder()
    try:
        finder.feed(page_html or "")
    except Exception:
        pass
    seen, result = set(), []
    for title, href in finder.found:
        url = urllib.parse.urljoin(base_url, href)
        if url not in seen:
            seen.add(url)
            result.append((title, url))
    return result


def _decode(data):
    for encoding in ("utf-8", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def resolve(url, user_agent="AudioMail", opener=urllib.request.urlopen):
    """Assinar: baixa o endereço; se for uma página comum, procura o feed dela.

    Devolve ``(url_do_feed, feed)``."""
    data, final = fetch(url, user_agent, opener=opener)
    try:
        return final, parse_feed(data, final)
    except FeedError:
        pass
    links = discover_feed_links(_decode(data), final)
    if not links:
        raise FeedError("Não achei um feed RSS nesse endereço. Confira se é o endereço do feed ou de um site que tenha feed.")
    feed_url = links[0][1]
    data, final = fetch(feed_url, user_agent, opener=opener)
    return final, parse_feed(data, final)


# ---------- itens guardados ----------

def merge_items(old_items, new_items, first_time=False):
    """Junta os itens novos aos guardados. Devolve ``(itens, novos)``.

    Os já conhecidos mantêm o estado de lido. Na primeira vez, tudo entra como não lido,
    mas não conta como novidade (para não avisar de dezenas de itens antigos de uma vez)."""
    known = {item["id"]: item for item in old_items}
    fresh = []
    merged = []
    for item in new_items:
        if not item.get("id"):
            continue
        if item["id"] in known:
            kept = dict(known.pop(item["id"]))
            for key in ("title", "link", "date", "summary", "audio", "duration"):
                if item.get(key):
                    kept[key] = item[key]
            merged.append(kept)
        else:
            entry = dict(item, read=False)
            merged.append(entry)
            if not first_time:
                fresh.append(entry)
    merged.extend(known.values())   # os que saíram do feed continuam guardados
    merged.sort(key=lambda i: i.get("date") or "", reverse=True)
    return merged[:MAX_ITEMS], fresh


def unread_count(items):
    return sum(1 for item in items if not item.get("read"))


class FeedStore:
    """Os itens de cada feed (feeds.json), por endereço. Seguro entre threads."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.data = {}
        try:
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                self.data = loaded
        except (OSError, ValueError):
            self.data = {}

    def save(self):
        with self.lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            os.replace(tmp, self.path)

    def items(self, url):
        with self.lock:
            return list(self.data.get(url, {}).get("items", []))

    def info(self, url):
        with self.lock:
            entry = self.data.get(url, {})
            return {"checked": entry.get("checked", ""), "error": entry.get("error", ""),
                    "link": entry.get("link", "")}

    def update(self, url, feed):
        """Guarda o que veio do feed e devolve os itens novos."""
        with self.lock:
            entry = self.data.setdefault(url, {})
            first = "items" not in entry
            entry["items"], fresh = merge_items(entry.get("items", []), feed["items"], first_time=first)
            entry["link"] = feed.get("link", "")
            entry["checked"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            entry["error"] = ""
        return fresh

    def set_error(self, url, message):
        with self.lock:
            entry = self.data.setdefault(url, {})
            entry["error"] = message
            entry["checked"] = datetime.now().strftime("%Y-%m-%d %H:%M")

    def set_read(self, url, ids, read=True):
        ids = set(ids)
        with self.lock:
            for item in self.data.get(url, {}).get("items", []):
                if item["id"] in ids:
                    item["read"] = read

    def set_position(self, url, ident, seconds):
        """Onde a pessoa parou de ouvir o episódio."""
        with self.lock:
            for item in self.data.get(url, {}).get("items", []):
                if item["id"] == ident:
                    item["position"] = seconds

    def mark_all_read(self, url):
        with self.lock:
            for item in self.data.get(url, {}).get("items", []):
                item["read"] = True

    def forget(self, keep_urls):
        """Apaga os itens dos feeds que não estão mais assinados."""
        with self.lock:
            for url in list(self.data):
                if url not in keep_urls:
                    del self.data[url]


# ---------- textos ----------

def check_label(minutes):
    if not minutes:
        return "Não verificar sozinho"
    if minutes < 60:
        return "A cada %d minutos" % minutes
    hours = minutes // 60
    return "A cada hora" if hours == 1 else "A cada %d horas" % hours


def feed_label(title, unread):
    if not unread:
        return "%s, nenhum não lido" % title
    return "%s, 1 não lido" % title if unread == 1 else "%s, %d não lidos" % (title, unread)


def format_date(date):
    """'2026-12-09 14:30' vira '09/12/2026 14:30'."""
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})(?: (\d{2}:\d{2}))?", date or "")
    if not match:
        return date or ""
    year, month, day, hour = match.groups()
    return "%s/%s/%s%s" % (day, month, year, " " + hour if hour and hour != "00:00" else "")


def new_items_text(feed_title, count):
    return "%s: 1 item novo" % feed_title if count == 1 else "%s: %d itens novos" % (feed_title, count)
