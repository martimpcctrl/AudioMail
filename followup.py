"""Aguardando resposta: avisa se ninguém respondeu a uma mensagem enviada em X dias.

O prazo é escolhido na janela de escrever. Só na hora do prazo o AudioMail procura a
resposta nas pastas da conta; se achar, não diz nada. MainFrame herda FollowUpMixin.
"""
import datetime
import os
import threading
import time

import wx

import i18n
import mail_core as mc
from common import data_dir
from contacts import parse_addresses
from pending_store import PendingStore
from snooze import PendingDialog

DAYS = (0, 1, 2, 3, 5, 7, 14, 30)
DAY = 86400


def days_label(days):
    if not days:
        return "Não avisar"
    return "Em 1 dia" if days == 1 else "Em %d dias" % days


def recipients_of(fields):
    values = [(fields.get(k) or "").replace(";", ",") for k in ("to", "cc", "bcc")]
    return [(name or addr, addr) for name, addr in parse_addresses(*values) if addr]


def answers(item, header):
    """A mensagem que chegou é a resposta esperada? (mesmo assunto, de um dos destinatários)"""
    addr = mc.parseaddr(header.get("from_raw") or "")[1].lower()
    return addr in [r.lower() for r in item.get("recipients", [])] and \
        mc.normalize_subject(header.get("subject")).lower() == mc.normalize_subject(item.get("subject")).lower()


def describe(item, now=None):
    now = time.time() if now is None else now
    sent = datetime.datetime.fromtimestamp(item.get("sent", 0)).strftime("%d/%m/%Y")
    text = i18n.tr("%s: %s, enviada em %s") % (item.get("names", ""), item.get("subject", ""), sent)
    if item.get("overdue"):
        text = i18n.tr("Sem resposta") + ", " + text
    else:
        text += ", " + i18n.tr("aviso em %s") % \
            datetime.datetime.fromtimestamp(item["when"]).strftime("%d/%m/%Y %H:%M")
    return text + (" (%s)" % item["account"] if item.get("show_account") else "")


class FollowUpMixin:
    @property
    def awaiting(self):
        if getattr(self, "_awaiting", None) is None:
            self._awaiting = PendingStore(os.path.join(data_dir(), "aguardando.json"))
            self.asking_reply = set()
        return self._awaiting

    def await_reply(self, acc, fields, message_id, days):
        """Começa a contar o prazo de uma mensagem que acabou de sair."""
        people = recipients_of(fields)
        if not days or not people:
            return
        now = time.time()
        names = ", ".join(n for n, _ in people[:3]) + (i18n.tr(" e outros") if len(people) > 3 else "")
        try:
            self.awaiting.add(acc.email, now + days * DAY, sent=now, days=days, message_id=message_id or "",
                              recipients=[a for _, a in people], names=names, overdue=False,
                              subject=fields.get("subject") or "")
        except OSError:
            pass         # a mensagem já saiu; não conseguir anotar o prazo não pode parecer erro de envio

    def note_replies(self, acc, new):
        """Chegou mensagem: tira da espera as que foram respondidas."""
        for item in self.awaiting.items:
            if item["account"].lower() == acc.email.lower() and any(answers(item, m) for m in new):
                self.awaiting.remove(item["id"])

    def check_awaiting(self):
        connected = {a.email.lower(): a for a in self.accounts if a.client and not a.pending_login}
        for item in self.awaiting.due(connected):
            if not item.get("overdue") and item["id"] not in self.asking_reply:
                self.asking_reply.add(item["id"])
                self.look_for_reply(connected[item["account"].lower()], item)

    def look_for_reply(self, acc, item):
        client = acc.client.side()        # várias buscas: não faz a lista de mensagens esperar
        store = self.awaiting

        def work():
            try:
                found, err = client.has_reply(item.get("message_id"), item.get("recipients", []),
                                              item.get("subject", ""), item.get("sent", 0)), None
            except Exception as e:
                found, err = False, e
            wx.CallAfter(done, found, err)

        def done(found, err):
            self.asking_reply.discard(item["id"])
            if not self:
                return
            if err is not None:
                store.retry_later(item["id"])
            elif found:
                store.remove(item["id"])
            elif any(it["id"] == item["id"] for it in store.items):
                store.update(item["id"], overdue=True)
                if self.locked:
                    text = i18n.tr("Uma mensagem sua ainda está sem resposta.")
                else:
                    days = max(1, round((time.time() - item.get("sent", 0)) / DAY))
                    names, subject = item.get("names", ""), item.get("subject", "")
                    text = i18n.tr("Sem resposta de %s há 1 dia: %s") % (names, subject) if days == 1 else \
                        i18n.tr("Sem resposta de %s há %d dias: %s") % (names, days, subject)
                self.pending_alert("Aguardando resposta", text)

        threading.Thread(target=work, daemon=True).start()

    def open_awaiting(self):
        many = len({it["account"] for it in self.awaiting.items}) > 1
        items = [dict(it, show_account=many) for it in self.awaiting.items]
        dlg = PendingDialog(self, "Aguardando resposta", "Nenhuma mensagem aguardando resposta.", items, describe,
                            [("Escrever de novo", "write"), ("Esperar mais 3 dias", "wait"),
                             ("Parar de esperar", "stop")])
        action = dlg.action if dlg.ShowModal() == wx.ID_OK else None
        dlg.Destroy()
        self.list.SetFocus()
        if not action:
            return
        what, item = action
        if what == "stop":
            self.awaiting.remove(item["id"])
            self.announce("O AudioMail não vai mais esperar esta resposta.")
        elif what == "wait":
            when = max(item["when"], time.time()) + 3 * DAY
            self.awaiting.update(item["id"], when=when, overdue=False, retry_at=0)
            self.announce(i18n.tr("Novo aviso em %s.") %
                          datetime.datetime.fromtimestamp(when).strftime("%d/%m/%Y %H:%M"))
        elif what == "write":
            acc = next((a for a in self.accounts if a.email.lower() == item["account"].lower()), None)
            if acc is None or not acc.client:
                i18n.message_box("A conta %s não está conectada." % item["account"], "Aviso",
                                 wx.OK | wx.ICON_WARNING, self)
                return
            if acc is not self.active:
                self.activate(acc)
            subject = item.get("subject", "")
            if not mc.re.match(r"(?i)\s*(re|res)\s*:", subject):
                subject = "Re: " + subject
            ident = item.get("message_id") or None
            self.compose(to=", ".join(item.get("recipients", [])), subject=subject,
                         in_reply_to=ident, references=ident)
