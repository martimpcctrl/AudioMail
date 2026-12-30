"""O corretor ortográfico do próprio Windows (o mesmo do Bloco de Notas). Sem interface.

O texto não sai do computador. Os idiomas são os que a pessoa tem instalados no Windows.
As posições são em unidades UTF-16, as mesmas do campo de texto do Windows (um emoji vale 2).
"""
import re
from ctypes import POINTER, c_int, c_void_p, c_wchar_p, cast, windll
from ctypes.wintypes import BOOL, LPCWSTR, ULONG

import comtypes
import comtypes.client
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

DEFAULTS = {"pt": "pt-BR", "en": "en-US", "es": "es-ES"}
_SKIP = re.compile(r"(?i)https?://\S+|www\.\S+|\S+@\S+\.\S+|\[link \d+\]")
_QUOTE = re.compile(r"(?i)^(em|on|el) .{5,160}(escreveu|wrote|escribió):\s*$")
_OUT_STR = POINTER(c_void_p)


class SpellError(Exception):
    pass


class _EnumString(IUnknown):
    _iid_ = GUID("{00000101-0000-0000-C000-000000000046}")
    _methods_ = [COMMETHOD([], c_int, "Next", (["in"], ULONG), (["in"], _OUT_STR), (["in"], POINTER(ULONG)))]


class _Error(IUnknown):
    _iid_ = GUID("{B7C82D61-FBE8-4B47-9B27-6C0D2E0DE0A3}")
    _methods_ = [COMMETHOD([], HRESULT, "StartIndex", (["out"], POINTER(ULONG))),
                 COMMETHOD([], HRESULT, "Length", (["out"], POINTER(ULONG))),
                 COMMETHOD([], HRESULT, "Action", (["out"], POINTER(c_int))),
                 COMMETHOD([], HRESULT, "Replacement", (["in"], _OUT_STR))]


class _EnumError(IUnknown):
    _iid_ = GUID("{803E3BD4-2828-4410-8290-418D1D73C762}")
    _methods_ = [COMMETHOD([], c_int, "Next", (["in"], POINTER(POINTER(_Error))))]


class _Checker(IUnknown):
    _iid_ = GUID("{B6FD0B71-E2BC-4653-8D05-F197E412770B}")
    _methods_ = [COMMETHOD([], HRESULT, "LanguageTag", (["in"], _OUT_STR)),
                 COMMETHOD([], HRESULT, "Check", (["in"], LPCWSTR), (["out"], POINTER(POINTER(_EnumError)))),
                 COMMETHOD([], HRESULT, "Suggest", (["in"], LPCWSTR), (["out"], POINTER(POINTER(_EnumString)))),
                 COMMETHOD([], HRESULT, "Add", (["in"], LPCWSTR)),
                 COMMETHOD([], HRESULT, "Ignore", (["in"], LPCWSTR))]


class _Factory(IUnknown):
    _iid_ = GUID("{8E018A9D-2415-4677-BF08-794EA61F94BB}")
    _methods_ = [COMMETHOD([], HRESULT, "Languages", (["out"], POINTER(POINTER(_EnumString)))),
                 COMMETHOD([], HRESULT, "IsSupported", (["in"], LPCWSTR), (["out"], POINTER(BOOL))),
                 COMMETHOD([], HRESULT, "Create", (["in"], LPCWSTR), (["out"], POINTER(POINTER(_Checker))))]


def _take(pointer):
    """O texto devolvido pelo Windows, liberando a memória dele."""
    if not pointer.value:
        return ""
    try:
        return cast(pointer, c_wchar_p).value or ""
    finally:
        windll.ole32.CoTaskMemFree(pointer)


def _strings(enum, limit=1000):
    out = []
    while len(out) < limit:
        item, got = c_void_p(), ULONG()
        if enum.Next(1, item, got) != 0 or not got.value:
            break
        out.append(_take(item))
    return out


def _factory():
    try:
        return comtypes.client.CreateObject(GUID("{7AB36653-1796-484B-BDFA-E74F1DB7C1DC}"), interface=_Factory)
    except Exception:
        raise SpellError("O corretor ortográfico do Windows não está disponível neste computador.")


def languages():
    """Os idiomas do corretor instalados, como 'pt-BR'."""
    return _strings(_factory().Languages())


def pick_language(wanted, interface, available):
    """O idioma escolhido, o da interface, ou o primeiro que houver."""
    for tag in (wanted, DEFAULTS.get(interface, "pt-BR")):
        if tag in available:
            return tag
    same = [t for t in available if t.split("-")[0] == interface]
    return (same or list(available) or [""])[0]


class Checker:
    def __init__(self, language):
        self.language = language
        try:
            self.com = _factory().Create(language)
        except comtypes.COMError:
            raise SpellError("O corretor ortográfico do Windows não tem esse idioma instalado.")

    def errors(self, text):
        """[(início, fim, palavra, troca)] em unidades UTF-16; ``troca`` só quando o Windows
        tem certeza ('' também quer dizer apagar uma palavra repetida)."""
        skip = [(units(text[:m.start()]), units(text[:m.end()])) for m in _SKIP.finditer(text)]
        data = text.encode("utf-16-le", "surrogatepass")
        enum, out = self.com.Check(text), []
        while True:
            error = POINTER(_Error)()
            if enum.Next(error) != 0 or not error:
                break
            start = error.StartIndex()
            end = start + error.Length()
            if any(a < end and start < b for a, b in skip):
                continue
            action, fix = error.Action(), None
            if action == 2:
                raw = c_void_p()
                error.Replacement(raw)
                fix = _take(raw)
            elif action == 3:
                fix = ""
            out.append((start, end, data[start * 2:end * 2].decode("utf-16-le", "replace"), fix))
        return out

    def suggest(self, word):
        return [s for s in _strings(self.com.Suggest(word), 12) if s != word]

    def add(self, word):
        """Guarda no dicionário pessoal do Windows (vale para os outros programas também)."""
        self.com.Add(word)


def units(text):
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def own_part(text):
    """O que a pessoa escreveu: para antes da mensagem respondida ou encaminhada."""
    total = 0
    for line in text.split("\n"):
        if line.startswith(">") or line.startswith("---------- ") or _QUOTE.match(line):
            return text[:total]
        total += len(line) + 1
    return text


def context(text, start, end, around=60):
    """O trecho em volta do erro, numa linha só."""
    data = text.encode("utf-16-le", "surrogatepass")
    a = data[max(0, start - around) * 2:start * 2].decode("utf-16-le", "ignore").split("\n")[-1]
    b = data[end * 2:(end + around) * 2].decode("utf-16-le", "ignore").split("\n")[0]
    return (a + data[start * 2:end * 2].decode("utf-16-le", "ignore") + b).strip()
