"""Código de verificação, aviso de golpe e boleto nas janelas.

MessageToolsMixin vai na janela principal; ReadToolsMixin, na janela de leitura.
"""
import datetime
import threading
import time

import wx

import attachment_text as at
import boleto
import codes
import compose_extras as cx
import i18n
import scam
import speech
from ai_features import copy_text
from common import save_config, set_name

MAX_NEW = 5            # chegou mais que isso de uma vez: não é alguém esperando um código


def code_text(code):
    return i18n.tr("Código %s copiado.") % codes.spoken(code)


class MessageToolsMixin:
    """O último código que chegou, e o atalho para copiar."""

    def look_for_codes(self, acc, new):
        """Procura o código nas mensagens que acabaram de chegar, sem marcar como lidas."""
        if not self.setting("detect_codes") or len(new) > MAX_NEW or not acc.client or self.locked:
            return
        client = acc.client.side()

        def work():
            for m in new:       # da mais nova para a mais antiga
                try:
                    code = codes.find_code(m["subject"], client.peek_message("INBOX", m["uid"])["body"])
                except Exception:
                    code = codes.find_code(m["subject"])
                if code:
                    wx.CallAfter(self.code_arrived, code)
                    return

        threading.Thread(target=work, daemon=True).start()

    def code_arrived(self, code):
        if not self or self.locked:
            return
        self.last_code = (code, time.time())
        self.listen_code_key()
        if self.setting("notify"):
            self.toast("Código de verificação", i18n.tr("Código %s. Ctrl+Shift+F9 copia.") % code)
        if self.setting("speak"):
            speech.speak(i18n.tr("Código %s. Ctrl+Shift+F9 copia.") % codes.spoken(code))
        self.SetStatusText(i18n.tr("Código %s. Ctrl+Shift+F9 copia.") % code)

    def fresh_code(self):
        code, when = getattr(self, "last_code", None) or ("", 0)
        return code if code and time.time() - when < codes.FRESH_SECONDS else ""

    def listen_code_key(self):
        """Enquanto o código vale, o atalho funciona também fora do AudioMail (no navegador,
        por exemplo, onde a pessoa vai colar). Depois, a tecla volta a ser dos outros programas."""
        timer = getattr(self, "code_timer", None)
        if timer is not None:
            timer.Stop()
        else:
            self.code_key = wx.NewIdRef()
            self.Bind(wx.EVT_HOTKEY, lambda e: self.copy_code(), id=self.code_key)
        self.drop_code_key()
        self.code_key_on = self.RegisterHotKey(self.code_key, wx.MOD_CONTROL | wx.MOD_SHIFT, wx.WXK_F9)
        self.code_timer = wx.CallLater(codes.FRESH_SECONDS * 1000, self.forget_code)

    def drop_code_key(self):
        if getattr(self, "code_key_on", False):
            self.UnregisterHotKey(self.code_key)
            self.code_key_on = False

    def forget_code(self):
        if self:
            self.last_code = None
            self.drop_code_key()

    def copy_code(self):
        if self.locked:
            return
        code = self.fresh_code()
        if code:
            copy_text(code)
            self.announce(code_text(code))
            return
        _, row = self.selected()
        if row is None or not self.active or not self.active.client:
            self.announce("Nenhum código de verificação recente.")
            return
        client, raw, uid = self.active.client, self.active.current_raw, row["uids"][0]

        def done(full):
            found = codes.find_code(full["subject"], full["body"])
            if found:
                copy_text(found)
                self.announce(code_text(found))
            else:
                self.announce("Não achei código de verificação nesta mensagem.")

        self.run(lambda: client.peek_message(raw, uid), done, "Procurando o código")

    def add_reminder(self, title, moment):
        self.cfg.setdefault("reminders", []).append(
            {"title": title, "when": moment.isoformat(timespec="minutes")})
        save_config(self.cfg)


class ReadToolsMixin:
    """Na leitura: confirmar links suspeitos, copiar o código e ver o boleto."""

    def confirm_link(self, url):
        warning = self.risky.get(url)
        if not warning:
            return True
        return i18n.message_box(i18n.tr("Atenção, possível golpe.") + " " + warning + "\n\n" +
                                i18n.tr("Abrir mesmo assim?"), "Link suspeito",
                                wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING, self) == wx.YES

    def on_copy_code(self, evt=None):
        copy_text(self.code)
        self.announce(code_text(self.code))

    def pdf_attachments(self):
        return [a for a in self.attachments or () if a["name"].lower().endswith(".pdf")
                or a.get("type") == "application/pdf"]

    def on_boleto(self, evt=None):
        if getattr(self, "reading_boleto", False):
            return
        found = boleto.find("\n".join(body for _, body in self.sections or ()))
        pdfs = self.pdf_attachments()
        if found or not pdfs:
            self.show_boletos(found, [])
            return
        self.reading_boleto = True
        self.announce("Procurando o boleto nos anexos.")
        from mail_core import part_bytes

        def work():
            hits, problems = [], []
            for att in pdfs:
                try:
                    text = at.extract_text(att["name"], "application/pdf", part_bytes(att["part"]))
                    hits += [b for b in boleto.find(text) if b["digits"] not in [h["digits"] for h in hits]]
                except Exception as e:
                    problems.append("%s: %s" % (att["name"], i18n.tr(str(e))))
            wx.CallAfter(self.show_boletos, hits, problems)

        threading.Thread(target=work, daemon=True).start()

    def show_boletos(self, found, problems):
        if not self:
            return
        self.reading_boleto = False
        if not found:
            text = i18n.tr("Não achei a linha digitável de um boleto nesta mensagem.")
            i18n.message_box("\n".join([text] + problems), "Boleto", wx.OK | wx.ICON_INFORMATION, self)
            return
        dlg = BoletoDialog(self, found, self.announce, self.add_reminder)
        dlg.ShowModal()
        dlg.Destroy()
        self.text.SetFocus()


class BoletoDialog(wx.Dialog):
    def __init__(self, parent, found, announce, add_reminder=None):
        super().__init__(parent, title=i18n.tr("Boleto"), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.found, self.announce, self.add_reminder = found, announce, add_reminder
        sizer = wx.BoxSizer(wx.VERTICAL)
        self.choice = None
        if len(found) > 1:
            label = i18n.tr("Boletos da mensagem")
            sizer.Add(wx.StaticText(self, label=label), 0, wx.LEFT | wx.TOP, 10)
            self.choice = set_name(wx.ListBox(self, choices=[
                "%s, %s, %s" % (b["issuer"], boleto.money(b["cents"]), boleto.due_text(b["due"])) for b in found]),
                label)
            self.choice.SetSelection(0)
            self.choice.Bind(wx.EVT_LISTBOX, lambda e: self.show())
            sizer.Add(self.choice, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        label = i18n.tr("Dados do boleto")
        sizer.Add(wx.StaticText(self, label=label), 0, wx.LEFT | wx.TOP, 10)
        self.text = set_name(wx.TextCtrl(self, style=wx.TE_MULTILINE | wx.TE_READONLY, size=(560, 120)), label)
        sizer.Add(self.text, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        note = wx.StaticText(self, label=i18n.tr(
            "Antes de pagar, confira no aplicativo do banco o nome de quem vai receber."))
        sizer.Add(note, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)
        specs = [("Copiar linha digitável", self.on_copy, wx.ID_ANY),
                 ("Copiar valor", self.on_copy_value, wx.ID_ANY)]
        if add_reminder:
            specs.append(("Criar lembrete", self.on_reminder, wx.ID_ANY))
        buttons = cx._buttons(self, sizer, specs + [("Fechar", None, wx.ID_CANCEL)])
        self.value_btn = buttons[1]
        self.SetSizerAndFit(sizer)
        self.CentreOnParent()
        self.show()
        (self.choice or self.text).SetFocus()

    def current(self):
        return self.found[max(0, self.choice.GetSelection()) if self.choice else 0]

    def show(self):
        self.text.SetValue(boleto.describe(self.current()))
        self.text.SetInsertionPoint(0)
        self.value_btn.Enable(self.current()["cents"] is not None)

    def on_copy(self, evt=None):
        copy_text(self.current()["digits"])       # só os números: todo banco aceita colar assim
        self.announce("Linha digitável copiada.")

    def on_copy_value(self, evt=None):
        copy_text(boleto.money(self.current()["cents"]).replace("R$ ", ""))
        self.announce("Valor copiado.")

    def on_reminder(self, evt=None):
        b = self.current()
        when = cx.ask_moment(self, boleto.reminder_start(b["due"]), title="Criar lembrete",
                             day_label="Dia do lembrete", ok_label="Criar lembrete",
                             note="O AudioMail avisa na hora marcada se estiver aberto (pode estar na bandeja).")
        if when is None:
            return
        title = i18n.tr("Pagar boleto: %s, %s") % (b["issuer"], boleto.money(b["cents"]))
        if b["due"]:
            title += ", " + i18n.tr("vence em %s") % b["due"].strftime("%d/%m/%Y")
        self.add_reminder(title, when)
        self.announce(i18n.tr("Lembrete criado para %s.") % when.strftime("%d/%m/%Y %H:%M"))


def scam_info(frame, fulls):
    """``(linha de aviso, links suspeitos)`` das mensagens abertas, se a opção estiver ligada."""
    if not frame.setting("scam_warnings"):
        return "", {}
    warnings, risky = [], {}
    for full in fulls:
        found, links = scam.check(full)
        warnings += [w for w in found if w not in warnings]
        risky.update(links)
    return scam.warning_line(warnings), risky
