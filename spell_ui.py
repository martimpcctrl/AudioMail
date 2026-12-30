"""F7 na janela de escrever: percorre os erros, fala a palavra soletrada e dá as sugestões."""
import wx

import i18n
import spellcheck as sc
import speech
from common import set_name


def spelled(word):
    return ", ".join(word)


class SpellDialog(wx.Dialog):
    """Um erro de cada vez. ``fields``: [(campo, só a parte escrita pela pessoa?)]."""

    def __init__(self, parent, fields, checker, available, announce, on_language=None):
        super().__init__(parent, title=i18n.tr("Verificar ortografia"))
        self.fields, self.checker, self.announce = fields, checker, announce
        self.available, self.on_language = available, on_language
        self.index, self.start = 0, 0
        self.ignored, self.replace_all = set(), {}
        self.error, self.changed = None, 0
        sizer = wx.BoxSizer(wx.VERTICAL)

        def field(label, make):
            label = i18n.tr(label)
            sizer.Add(wx.StaticText(self, label=label), 0, wx.LEFT | wx.TOP, 10)
            ctrl = set_name(make(), label)
            sizer.Add(ctrl, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
            return ctrl

        self.new = field("Trocar por", lambda: wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER))
        self.list = field("Sugestões", lambda: wx.ListBox(self, size=(480, 130)))
        self.where = field("Trecho", lambda: wx.TextCtrl(self, style=wx.TE_READONLY))
        self.list.Bind(wx.EVT_LISTBOX, self.on_pick)
        self.list.Bind(wx.EVT_LISTBOX_DCLICK, self.on_replace)
        self.new.Bind(wx.EVT_TEXT_ENTER, self.on_replace)
        row = wx.WrapSizer(wx.HORIZONTAL)
        for label, handler in (("&Trocar", self.on_replace), ("Trocar t&odas", self.on_replace_all),
                               ("&Ignorar", self.on_ignore), ("Ignorar to&das", self.on_ignore_all),
                               ("&Adicionar ao dicionário", self.on_add),
                               ("&Soletrar de novo", lambda e: self.say())):
            b = wx.Button(self, label=i18n.tr(label))
            b.Bind(wx.EVT_BUTTON, handler)
            row.Add(b, 0, wx.RIGHT | wx.BOTTOM, 8)
            if handler == self.on_replace:
                b.SetDefault()
        sizer.Add(row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 10)
        self.lang = field("Idioma do corretor", lambda: wx.Choice(self, choices=list(available)))
        self.lang.SetStringSelection(checker.language)
        self.lang.Bind(wx.EVT_CHOICE, self.on_lang)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.Button(self, wx.ID_CANCEL, i18n.tr("Fechar")))
        sizer.Add(row, 0, wx.ALL, 10)
        self.SetSizerAndFit(sizer)
        self.CentreOnParent()

    # ---- percorrer ----
    def text_of(self, i):
        ctrl, own = self.fields[i]
        return sc.own_part(ctrl.GetValue()) if own else ctrl.GetValue()

    def find_next(self):
        """Acha o próximo erro (fazendo as trocas já pedidas em Trocar todas). False no fim."""
        while self.index < len(self.fields):
            text = self.text_of(self.index)
            hit = next((e for e in self.checker.errors(text)
                        if e[0] >= self.start and e[2] not in self.ignored), None)
            if hit is None:
                self.index, self.start = self.index + 1, 0
                continue
            if hit[2] in self.replace_all:
                self.put(hit, self.replace_all[hit[2]])
                continue
            self.error, self.context = hit, sc.context(text, hit[0], hit[1])
            return True
        self.error = None
        return False

    def put(self, error, new):
        ctrl = self.fields[self.index][0]
        ctrl.Replace(error[0], error[1], new)
        self.start = error[0] + sc.units(new)
        self.changed += 1

    def advance(self):
        if self.find_next():
            self.show()
        else:
            self.EndModal(wx.ID_OK)

    def show(self):
        start, end, word, fix = self.error
        ctrl = self.fields[self.index][0]
        ctrl.SetSelection(start, end)
        ctrl.ShowPosition(start)
        self.options = self.checker.suggest(word) if fix is None else [fix]
        self.list.Set([o or i18n.tr("Apagar a palavra repetida") for o in self.options])
        if self.options:
            self.list.SetSelection(0)
        self.new.SetValue(self.options[0] if self.options else word)
        self.where.SetValue(self.context)
        self.new.SetFocus()
        self.new.SelectAll()
        wx.CallLater(150, self.say)     # depois de o leitor falar o campo, para não ser cortado

    def say(self):
        if not self or not self.error:
            return
        word = self.error[2]
        text = i18n.tr("Erro: %s. %s.") % (word, spelled(word))
        if self.options:
            text += " " + i18n.tr("Sugestões: %s.") % ", ".join(
                o or i18n.tr("Apagar a palavra repetida") for o in self.options[:3])
        else:
            text += " " + i18n.tr("Sem sugestões.")
        speech.speak(text, interrupt=True)

    # ---- botões ----
    def on_pick(self, evt=None):
        i = self.list.GetSelection()
        if i != wx.NOT_FOUND and self.options:
            self.new.SetValue(self.options[i])

    def on_replace(self, evt=None):
        self.put(self.error, self.new.GetValue())
        self.advance()

    def on_replace_all(self, evt=None):
        self.replace_all[self.error[2]] = self.new.GetValue()
        self.on_replace()

    def on_ignore(self, evt=None):
        self.start = self.error[1]
        self.advance()

    def on_ignore_all(self, evt=None):
        self.ignored.add(self.error[2])
        self.on_ignore()

    def on_add(self, evt=None):
        self.checker.add(self.error[2])
        self.on_ignore_all()

    def on_lang(self, evt=None):
        try:
            self.checker = sc.Checker(self.lang.GetStringSelection())
        except sc.SpellError as e:
            i18n.message_box(str(e), "Verificar ortografia", wx.OK | wx.ICON_WARNING, self)
            return
        if self.on_language:
            self.on_language(self.checker.language)
        self.index, self.start = 0, 0
        self.advance()


class SpellMixin:
    """Na janela de escrever: self.subject, self.body e self.spell (opções da janela principal)."""

    def on_spell(self, evt=None):
        cfg = getattr(self, "spell", None) or {}
        try:
            available = sc.languages()
            tag = sc.pick_language(cfg.get("language", ""), cfg.get("interface", "pt"), available)
            if not tag:
                raise sc.SpellError("O Windows não tem nenhum idioma de corretor instalado. Instale em "
                                    "Configurações do Windows, Hora e idioma, Idioma e região.")
            checker = sc.Checker(tag)
        except sc.SpellError as e:
            i18n.message_box(str(e), "Verificar ortografia", wx.OK | wx.ICON_WARNING, self)
            return
        back = wx.Window.FindFocus()
        dlg = SpellDialog(self, [(self.subject, False), (self.body, True)], checker, available,
                          self.announce, cfg.get("save"))
        if dlg.find_next():
            wx.CallAfter(dlg.show)
            finished = dlg.ShowModal() == wx.ID_OK
            said = i18n.tr("Fim da verificação. %d correções.") % dlg.changed if finished else \
                i18n.tr("Verificação interrompida. %d correções.") % dlg.changed
        else:
            said = i18n.tr("Nenhum erro de ortografia.")
        dlg.Destroy()
        (back if back in (self.subject, self.body) else self.body).SetFocus()
        self.announce(said, box=True)
