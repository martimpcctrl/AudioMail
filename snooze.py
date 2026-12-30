"""Adiar mensagem: ela sai da caixa de entrada e volta, como não lida, na hora marcada.

A mensagem vai para a pasta Adiadas no servidor, então some também do celular e do site.
Quem a traz de volta é o AudioMail, por isso ele precisa estar aberto (pode ser na bandeja);
se estiver fechado na hora, ela volta assim que o programa abrir e a conta conectar.
MainFrame herda SnoozeMixin.
"""
import datetime
import os
import threading
import time

import wx

import i18n
import mail_core as mc
import speech
import compose_extras as cx
from common import data_dir, set_name
from pending_store import PendingStore

FOLDER = "Adiadas"
DAYS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")


def choices(now=None):
    """[(texto, datetime)] das horas prontas, só as que ainda não passaram."""
    now = now or datetime.datetime.now()

    def at(days, hour):
        return datetime.datetime.combine(now.date() + datetime.timedelta(days=days), datetime.time(hour))

    later = (now + datetime.timedelta(hours=3)).replace(second=0, microsecond=0)
    out = [("Daqui a 3 horas", later)]
    if now < at(0, 19):
        out.append(("Hoje à noite", at(0, 20)))
    out.append(("Amanhã de manhã", at(1, 9)))
    out.append(("Amanhã à tarde", at(1, 14)))
    to_saturday = (5 - now.weekday()) % 7
    if to_saturday > 1:
        out.append(("Sábado", at(to_saturday, 9)))
    to_monday = (7 - now.weekday()) % 7 or 7
    if to_monday > 1:
        out.append(("Segunda-feira", at(to_monday, 9)))
    if to_monday != 7:
        out.append(("Daqui a uma semana", at(7, 9)))
    return out


def moment_text(moment):
    return "%s, %s" % (i18n.tr(DAYS[moment.weekday()]), moment.strftime("%d/%m/%Y %H:%M"))


def ask_custom(parent, initial=None):
    return cx.ask_moment(
        parent, initial, title="Adiar mensagem", day_label="Dia em que ela volta", ok_label="Adiar",
        note="A mensagem volta no horário escolhido se o AudioMail estiver aberto (pode estar na bandeja). "
             "Se estiver fechado, ela volta assim que você abrir o programa.")


class SnoozeDialog(wx.Dialog):
    """Quando a mensagem volta: self.when (datetime)."""

    def __init__(self, parent):
        super().__init__(parent, title=i18n.tr("Adiar mensagem"))
        self.when = None
        self.options = choices()
        sizer = wx.BoxSizer(wx.VERTICAL)
        label = i18n.tr("Quando a mensagem deve voltar?")
        sizer.Add(wx.StaticText(self, label=label), 0, wx.LEFT | wx.TOP, 10)
        texts = ["%s (%s)" % (i18n.tr(t), moment_text(m)) for t, m in self.options]
        self.list = set_name(wx.ListBox(self, choices=texts + [i18n.tr("Escolher dia e hora...")],
                                        size=(460, 200)), label)
        self.list.SetSelection(0)
        self.list.Bind(wx.EVT_LISTBOX_DCLICK, self.on_ok)
        sizer.Add(self.list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        ok, _ = cx._buttons(self, sizer, [("Adiar", self.on_ok, wx.ID_OK), ("Cancelar", None, wx.ID_CANCEL)])
        ok.SetDefault()
        self.SetSizerAndFit(sizer)
        self.CentreOnParent()
        self.list.SetFocus()

    def on_ok(self, evt=None):
        i = self.list.GetSelection()
        if i == wx.NOT_FOUND:
            return
        self.when = self.options[i][1] if i < len(self.options) else ask_custom(self)
        if self.when is not None:
            self.EndModal(wx.ID_OK)


class PendingDialog(wx.Dialog):
    """Lista com ações, usada pelas adiadas e por Aguardando resposta. self.action = (ação, item)."""

    def __init__(self, parent, title, empty, items, describe, actions):
        super().__init__(parent, title=i18n.tr(title), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.items, self.action = items, None
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(wx.StaticText(self, label=i18n.tr(title)), 0, wx.LEFT | wx.TOP, 10)
        self.list = set_name(wx.ListBox(self, choices=[describe(it) for it in items] or [i18n.tr(empty)],
                                        size=(-1, 260)), i18n.tr(title))
        self.list.SetSelection(0)
        sizer.Add(self.list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
        specs = [(label, lambda e, w=what: self.finish(w), wx.ID_ANY) for label, what in actions]
        buttons = cx._buttons(self, sizer, specs + [("Fechar", None, wx.ID_CANCEL)])
        for b in buttons[:-1]:
            b.Enable(bool(items))
        if items:
            buttons[0].SetDefault()
        self.SetSizer(sizer)
        self.SetSize((680, 420))
        self.CentreOnParent()
        self.list.SetFocus()

    def finish(self, what):
        i = self.list.GetSelection()
        if self.items and i != wx.NOT_FOUND:
            self.action = (what, self.items[i])
            self.EndModal(wx.ID_OK)


def describe(item):
    moment = datetime.datetime.fromtimestamp(item["when"])
    text = i18n.tr("Volta em %s: %s, %s") % (moment_text(moment), item.get("from", ""), item.get("subject", ""))
    return text + (" (%s)" % item["account"] if item.get("show_account") else "")


class SnoozeMixin:
    @property
    def snoozed(self):
        if getattr(self, "_snoozed", None) is None:
            self._snoozed = PendingStore(os.path.join(data_dir(), "adiadas.json"))
            self.waking = set()          # voltando agora, para o relógio não pedir duas vezes
        return self._snoozed

    def snooze_selected(self, rows=None):
        rows = self._targets(rows)
        if not rows:
            return
        if any(self.folder_has(flag) for flag in ("\\drafts", "\\trash", "\\junk")):
            self.announce("Mensagens desta pasta não podem ser adiadas.")
            return
        acc = self.active
        if mc.decode_imap_utf7(acc.current_raw).lower() == FOLDER.lower():
            self.announce("Esta mensagem já está adiada. Para mudar a hora, use Mensagem, Mensagens adiadas.")
            return
        dlg = SnoozeDialog(self)
        when = dlg.when if dlg.ShowModal() == wx.ID_OK else None
        dlg.Destroy()
        self.list.SetFocus()
        if when is None:
            return
        raw, uids, store = acc.current_raw, self._uids(rows), self.snoozed
        info = {m["uid"]: (m["from"], m["subject"]) for m in self.messages}
        stamp = time.mktime(when.timetuple())
        new_folder = not any(mc.decode_imap_utf7(f["raw"]).lower() == FOLDER.lower() for f in acc.folders)

        def action(client):
            added = []

            def before_move(idents):
                for uid, ident in zip(uids, idents):
                    sender, subject = info.get(uid, ("", ""))
                    added.append(store.add(acc.email, stamp, message_id=ident, subject=subject,
                                           **{"from": sender}))
            try:
                client.snooze(raw, uids, FOLDER, before_move)
            except Exception:
                for item in added:
                    store.remove(item["id"])
                raise
            if new_folder:
                wx.CallAfter(self.reload_folders, acc)

        said = i18n.tr("Adiada para %s.") % moment_text(when) if len(rows) == 1 else \
            i18n.tr("%d mensagens adiadas para %s.") % (len(rows), moment_text(when))
        self.stage(uids, action, said)

    # ---- voltar ----
    def wake_due_snoozed(self):
        connected = {a.email.lower(): a for a in self.accounts if a.client and not a.pending_login}
        for item in self.snoozed.due(connected):
            self.wake(connected[item["account"].lower()], item)

    def wake(self, acc, item):
        if item["id"] in self.waking:
            return
        self.waking.add(item["id"])
        client, store = acc.client, self.snoozed

        def work():
            uid, err = None, None
            try:
                with client.lock:
                    uid = client.unsnooze(FOLDER, item["message_id"])
                    if uid:
                        # a verificação só roda depois de soltar a conexão, e já encontra o UID
                        # aqui: regras e aviso de mensagem nova não valem para a que voltou
                        acc.returned.add(uid)
                store.remove(item["id"])
            except Exception as e:
                err = e
                store.retry_later(item["id"])
            wx.CallAfter(done, uid, err)

        def done(uid, err):
            self.waking.discard(item["id"])
            if not self or err is not None or uid is None:
                return           # sem erro e sem uid: a pessoa tirou a mensagem de lá por conta própria
            if self.locked:
                text = i18n.tr("Uma mensagem adiada voltou.")
            else:
                text = i18n.tr("Mensagem adiada voltou: %s, %s") % (item.get("from", ""), item.get("subject", ""))
            self.pending_alert("Mensagem adiada", text)
            if acc is self.active and acc.current_raw == "INBOX" and not acc.search and not acc.view_filter:
                self.refresh(quiet=True)
            else:
                self.check_account(acc)

        threading.Thread(target=work, daemon=True).start()

    def pending_alert(self, title, text):
        """Notificação, som e fala, conforme as Configurações."""
        if self.setting("notify"):
            self.toast(title, text)
        if self.setting("sound"):
            import sounds
            sounds.play(self.sound_path())
        if self.setting("speak"):
            speech.speak(text)
        self.SetStatusText(text)

    def open_snoozed(self):
        many = len({it["account"] for it in self.snoozed.items}) > 1
        items = [dict(it, show_account=many) for it in self.snoozed.items]
        dlg = PendingDialog(self, "Mensagens adiadas", "Nenhuma mensagem adiada.", items, describe,
                            [("Trazer de volta agora", "wake"), ("Mudar a hora", "change")])
        action = dlg.action if dlg.ShowModal() == wx.ID_OK else None
        dlg.Destroy()
        self.list.SetFocus()
        if not action:
            return
        what, item = action
        if what == "change":
            when = ask_custom(self, datetime.datetime.fromtimestamp(max(item["when"], time.time() + 3600)))
            if when:
                self.snoozed.update(item["id"], when=time.mktime(when.timetuple()), retry_at=0)
                self.announce(i18n.tr("Adiada para %s.") % moment_text(when))
            return
        acc = next((a for a in self.accounts if a.email.lower() == item["account"].lower()), None)
        if acc is None or not acc.client or acc.pending_login:
            i18n.message_box("A conta %s não está conectada." % item["account"], "Aviso",
                             wx.OK | wx.ICON_WARNING, self)
            return
        self.announce("Trazendo a mensagem de volta.")
        self.wake(acc, item)
