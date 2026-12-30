"""A parte da tela dos feeds RSS: a janela Feeds RSS (menu Ferramentas, Ctrl+Shift+N),
a seção Feeds RSS da janela Configurações (assinar e remover) e o aviso de itens novos."""
import html
import os
import re
import threading
import urllib.parse
import webbrowser

import wx

import feeds as fd
import i18n
import mail_core as mc
import message_text as mt
import podcast
import sounds
import speech
from common import data_dir, save_config, set_name
from version import APP_VERSION

USER_AGENT = "AudioMail/" + APP_VERSION + " (leitor de feeds)"


def _say(announce, text):
    if announce:
        announce(text)
    else:
        speech.speak(i18n.tr(text), interrupt=True)


def _feed_error_text(err):
    if isinstance(err, fd.FeedError):
        return i18n.tr(str(err))
    return i18n.tr("Não consegui abrir o endereço: %s") % err


def item_text(item, feed_title):
    """``(cabeçalho, corpo, links)`` de um item, para a janela de leitura."""
    summary = item.get("summary") or ""
    if item.get("link"):
        # links relativos ("/pagina") viram o endereço completo, a partir da notícia
        summary = re.sub(r"""(\b(?:href|src)\s*=\s*["'])([^"']+)""",
                         lambda m: m.group(1) + urllib.parse.urljoin(item["link"], html.unescape(m.group(2))),
                         summary, flags=re.I)
    body, links = mt.html_to_readable(summary)
    head = [i18n.tr("Título: %s") % item.get("title", ""), i18n.tr("Feed: %s") % feed_title]
    if item.get("date"):
        head.append(i18n.tr("Data: %s") % fd.format_date(item["date"]))
    if item.get("link"):
        head.append(i18n.tr("Endereço: %s") % item["link"])
        if mt.is_safe_link(item["link"]) and all(u != item["link"] for _, u in links):
            links = [(i18n.tr("Abrir a notícia no navegador"), item["link"])] + list(links)
            # os "[link N]" do texto andam uma casa por causa do link da notícia no começo
            body = mt.LINK_MARK.sub(lambda m: "[link %d]" % (int(m.group(1)) + 1), body)
    return "\n".join(head), body or i18n.tr("(item sem texto; use Abrir no navegador)"), links


def episode_text(item):
    """Coluna Episódio: a duração, ou só 'Áudio' quando o feed não diz."""
    if not item.get("audio"):
        return ""
    return podcast.clock(item["duration"]) if item.get("duration") else i18n.tr("Áudio")


def open_in_browser(parent, url, announce=None):
    if not url or not mt.is_safe_link(url):
        _say(announce, "Este item não tem endereço para abrir.")
        return
    try:
        opened = webbrowser.open(url)
    except Exception:
        opened = False
    if opened:
        _say(announce, "Abrindo no navegador.")
    else:
        i18n.message_box(i18n.tr("Não consegui abrir o navegador. Abra este endereço você mesmo:\n\n%s") % url,
                         "Feeds RSS", wx.OK | wx.ICON_INFORMATION, parent)


# ---------- janela Feeds RSS ----------

class FeedsDialog(wx.Dialog):
    """Lista dos feeds assinados e, embaixo, os itens do feed escolhido."""

    def __init__(self, frame):
        super().__init__(frame, title=i18n.tr("Feeds RSS"),
                         style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        self.frame = frame
        self.store = frame.feed_store
        self.subs = list(frame.setting("feeds") or [])
        self.items = []
        sizer = wx.BoxSizer(wx.VERTICAL)

        if not self.subs:
            sizer.Add(wx.StaticText(self, label=i18n.tr(
                "Você ainda não assinou nenhum feed. Para assinar, vá em Ferramentas, Configurações, seção Feeds RSS.")),
                0, wx.ALL, 10)

        label = i18n.tr("Feeds assinados")
        sizer.Add(wx.StaticText(self, label=label), 0, wx.LEFT | wx.TOP, 10)
        self.feed_list = set_name(wx.ListBox(self, size=(-1, 120)), label)
        sizer.Add(self.feed_list, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)

        label = i18n.tr("Itens do feed")
        sizer.Add(wx.StaticText(self, label=label), 0, wx.LEFT | wx.TOP, 10)
        self.item_list = set_name(wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL), label)
        self.item_list.InsertColumn(0, i18n.tr("Estado"), width=90)
        self.item_list.InsertColumn(1, i18n.tr("Título"), width=440)
        self.item_list.InsertColumn(2, i18n.tr("Data"), width=140)
        self.item_list.InsertColumn(3, i18n.tr("Episódio"), width=100)
        sizer.Add(self.item_list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)

        self.status = wx.StaticText(self, label="")
        sizer.Add(self.status, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)

        row = wx.WrapSizer(wx.HORIZONTAL)
        self.audio_buttons = []
        for text, handler in (("Abrir (Enter)", lambda e: self.open_item()),
                              ("Abrir no navegador (Ctrl+Enter)", lambda e: self.open_item_browser()),
                              ("Tocar episódio (Ctrl+T)", lambda e: self.play_item()),
                              ("Baixar episódio (Ctrl+D)", lambda e: self.download_item()),
                              ("Marcar como lido (Ctrl+Shift+L)", lambda e: self.mark_item(True)),
                              ("Marcar como não lido (Ctrl+Shift+U)", lambda e: self.mark_item(False)),
                              ("Marcar todos como lidos", lambda e: self.mark_all()),
                              ("Atualizar (F5)", lambda e: self.refresh())):
            b = wx.Button(self, label=i18n.tr(text))
            b.Bind(wx.EVT_BUTTON, handler)
            row.Add(b, 0, wx.RIGHT | wx.BOTTOM, 8)
            if "episódio" in text:
                self.audio_buttons.append(b)
        row.Add(wx.Button(self, wx.ID_CANCEL, i18n.tr("Fechar")), 0, wx.RIGHT | wx.BOTTOM, 8)
        sizer.Add(row, 0, wx.EXPAND | wx.ALL, 10)

        self.feed_list.Bind(wx.EVT_LISTBOX, lambda e: self.fill_items())
        self.feed_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda e: self.item_list.SetFocus())
        self.feed_list.Bind(wx.EVT_KEY_DOWN, self.on_feed_key)
        self.item_list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, lambda e: self.open_item())
        self.item_list.Bind(wx.EVT_KEY_DOWN, self.on_item_key)
        self.item_list.Bind(wx.EVT_LIST_ITEM_SELECTED, lambda e: self.update_audio_buttons())
        f5 = wx.NewIdRef()
        self.Bind(wx.EVT_MENU, lambda e: self.refresh(), id=f5)
        self.SetAcceleratorTable(wx.AcceleratorTable([(wx.ACCEL_NORMAL, wx.WXK_F5, f5)]))

        self.SetSizer(sizer)
        self.SetSize((760, 560))
        self.CentreOnParent()
        self.fill_feeds()
        if self.subs:
            self.feed_list.SetSelection(0)
            self.fill_items()
        self.feed_list.SetFocus()
        frame.feeds_dialog = self

    def Destroy(self):
        if getattr(self.frame, "feeds_dialog", None) is self:
            self.frame.feeds_dialog = None
        return super().Destroy()

    # ---- listas ----
    def current_sub(self):
        i = self.feed_list.GetSelection()
        return self.subs[i] if 0 <= i < len(self.subs) else None

    def fill_feeds(self):
        keep = self.feed_list.GetSelection()
        self.feed_list.Set([i18n.tr(fd.feed_label(s.get("title") or s["url"], fd.unread_count(self.store.items(s["url"]))))
                            for s in self.subs])
        if 0 <= keep < len(self.subs):
            self.feed_list.SetSelection(keep)

    def fill_items(self, keep_id=None):
        sub = self.current_sub()
        self.item_list.DeleteAllItems()
        self.items = self.store.items(sub["url"]) if sub else []
        selected = 0
        for n, item in enumerate(self.items):
            self.item_list.InsertItem(n, i18n.tr("Lido") if item.get("read") else i18n.tr("Não lido"))
            self.item_list.SetItem(n, 1, item.get("title", ""))
            self.item_list.SetItem(n, 2, fd.format_date(item.get("date", "")))
            self.item_list.SetItem(n, 3, episode_text(item))
            if item["id"] == keep_id:
                selected = n
        if self.items:
            self.item_list.SetItemState(selected, wx.LIST_STATE_SELECTED | wx.LIST_STATE_FOCUSED,
                                        wx.LIST_STATE_SELECTED | wx.LIST_STATE_FOCUSED)
            self.item_list.EnsureVisible(selected)
        self.update_audio_buttons()
        self.show_status()

    def update_audio_buttons(self):
        _, item = self.selected_item()
        for b in self.audio_buttons:
            b.Enable(bool(item and item.get("audio")))

    def show_status(self):
        sub = self.current_sub()
        if not sub:
            self.status.SetLabel("")
            return
        info = self.store.info(sub["url"])
        if info["error"]:
            text = i18n.tr("Última verificação com erro: %s") % i18n.tr(info["error"])
        elif not self.items:
            text = i18n.tr("Nenhum item ainda. Aperte F5 para atualizar.")
        elif info["checked"]:
            text = i18n.tr("Verificado em %s") % fd.format_date(info["checked"])
        else:
            text = ""
        self.status.SetLabel(text)
        set_name(self.status, text)

    def selected_item(self):
        i = self.item_list.GetFirstSelected()
        if i == -1:
            i = self.item_list.GetFocusedItem()
        return (i, self.items[i]) if 0 <= i < len(self.items) else (-1, None)

    # ---- teclas ----
    def on_feed_key(self, evt):
        if evt.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and self.items:
            self.item_list.SetFocus()
            return
        evt.Skip()

    def on_item_key(self, evt):
        key = evt.GetKeyCode()
        if key in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and evt.ControlDown():
            self.open_item_browser()
            return
        if evt.GetModifiers() == wx.MOD_CONTROL and key in (ord("T"), ord("D")):
            self.play_item() if key == ord("T") else self.download_item()
            return
        if evt.ControlDown() and evt.ShiftDown() and key in (ord("L"), ord("U")):
            self.mark_item(key == ord("L"))
            return
        evt.Skip()

    # ---- ações ----
    def set_read(self, item, read):
        sub = self.current_sub()
        self.store.set_read(sub["url"], [item["id"]], read)
        self.frame.save_feed_store()
        self.fill_items(keep_id=item["id"])
        self.fill_feeds()

    def open_item(self):
        i, item = self.selected_item()
        if item is None:
            _say(self.frame.announce, "Nenhum item escolhido.")
            return
        sub = self.current_sub()
        from dialogs import ReadDialog
        head, body, links = item_text(item, sub.get("title") or sub["url"])
        sections = [(head, body)]
        dlg = ReadDialog(self, item.get("title") or "Feeds RSS", mc.render_text("", sections), [],
                         self.frame.announce, sections=sections, translation=self.frame.translation,
                         ai_summary=self.frame.ai_summary, links=links, reply=False)
        if not item.get("read"):
            self.set_read(item, True)
        dlg.ShowModal()
        dlg.Destroy()
        self.item_list.SetFocus()

    def open_item_browser(self):
        _, item = self.selected_item()
        if item is None:
            _say(self.frame.announce, "Nenhum item escolhido.")
            return
        open_in_browser(self, item.get("link"), self.frame.announce)
        if not item.get("read"):
            self.set_read(item, True)

    def episode(self):
        """``(feed, item)`` do episódio escolhido, ou None (avisando por quê)."""
        _, item = self.selected_item()
        if item is None:
            _say(self.frame.announce, "Nenhum item escolhido.")
        elif not item.get("audio"):
            _say(self.frame.announce, "Este item não tem áudio.")
        else:
            return self.current_sub(), item
        return None

    def play_item(self):
        chosen = self.episode()
        if not chosen:
            return
        sub, item = chosen

        def save_position(seconds):
            self.store.set_position(sub["url"], item["id"], seconds)
            self.frame.save_feed_store()

        if not item.get("read"):
            self.set_read(item, True)
        try:
            dlg = podcast.PlayerDialog(self, item.get("title", ""), item["audio"], self.frame.announce,
                                       item.get("position", 0), save_position)
        except NotImplementedError:
            i18n.message_box("Este Windows não tem o reprodutor de mídia. Use Baixar episódio.",
                             "Tocar episódio", wx.OK | wx.ICON_WARNING, self)
            return
        dlg.ShowModal()
        dlg.Destroy()
        self.fill_items(keep_id=item["id"])     # para o próximo Tocar saber onde parou
        self.item_list.SetFocus()

    def download_item(self):
        chosen = self.episode()
        if chosen:
            podcast.download_dialog(self, chosen[1].get("title", ""), chosen[1]["audio"], USER_AGENT,
                                    self.frame.announce)
            self.item_list.SetFocus()

    def mark_item(self, read):
        _, item = self.selected_item()
        if item is None:
            _say(self.frame.announce, "Nenhum item escolhido.")
            return
        self.set_read(item, read)
        _say(self.frame.announce, "Marcado como lido." if read else "Marcado como não lido.")

    def mark_all(self):
        sub = self.current_sub()
        if not sub:
            return
        self.store.mark_all_read(sub["url"])
        self.frame.save_feed_store()
        self.fill_items()
        self.fill_feeds()
        _say(self.frame.announce, "Todos os itens deste feed foram marcados como lidos.")

    def refresh(self):
        if not self.subs:
            _say(self.frame.announce, "Nenhum feed assinado.")
            return
        self.frame.check_feeds(manual=True)

    def after_check(self):
        """Chamado pela janela principal quando termina de verificar os feeds."""
        _, item = self.selected_item()
        self.fill_feeds()
        self.fill_items(keep_id=item["id"] if item else None)


# ---------- seção das Configurações ----------

class FeedSettings:
    """A seção Feeds RSS da janela Configurações: assinar, remover e os avisos."""

    def __init__(self, dialog, section, check, settings):
        self.dialog = dialog
        self.subs = [dict(s) for s in settings.get("feeds") or []]
        self.busy = False
        parent = dialog.GetParent()
        self.announce = getattr(parent, "announce", None)

        panel, group = section("Feeds RSS")
        self.panel = panel
        group.Add(wx.StaticText(panel, label=i18n.tr(
            "Os feeds trazem as novidades de sites e blogs. Leia os itens em Ferramentas, Feeds RSS (Ctrl+Shift+N).")),
            0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        label = i18n.tr("Endereço do feed ou do site")
        group.Add(wx.StaticText(panel, label=label), 0, wx.LEFT | wx.TOP, 8)
        self.url = set_name(wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER), label)
        self.url.Bind(wx.EVT_TEXT_ENTER, lambda e: self.add())
        group.Add(self.url, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        self.add_btn = wx.Button(panel, label=i18n.tr("Assinar"))
        self.add_btn.Bind(wx.EVT_BUTTON, lambda e: self.add())
        group.Add(self.add_btn, 0, wx.LEFT | wx.TOP, 8)

        label = i18n.tr("Feeds assinados")
        group.Add(wx.StaticText(panel, label=label), 0, wx.LEFT | wx.TOP, 8)
        self.list = set_name(wx.ListBox(panel, size=(-1, 90)), label)
        self.list.Bind(wx.EVT_KEY_DOWN, self.on_list_key)
        group.Add(self.list, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        self.remove_btn = wx.Button(panel, label=i18n.tr("Remover feed (Del)"))
        self.remove_btn.Bind(wx.EVT_BUTTON, lambda e: self.remove())
        group.Add(self.remove_btn, 0, wx.LEFT | wx.TOP, 8)

        label = i18n.tr("Procurar itens novos nos feeds")
        group.Add(wx.StaticText(panel, label=label), 0, wx.LEFT | wx.TOP, 8)
        self.interval = set_name(wx.Choice(panel, choices=[i18n.tr(fd.check_label(m)) for m in fd.CHECK_MINUTES]), label)
        current = settings.get("feeds_check_minutes", 60)
        self.interval.SetSelection(fd.CHECK_MINUTES.index(current) if current in fd.CHECK_MINUTES else 2)
        group.Add(self.interval, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        self.notify = check(panel, group, "Mostrar notificação quando um feed tiver item novo", "feeds_notify")
        self.sound = check(panel, group, "Tocar som quando um feed tiver item novo", "feeds_sound")
        self.speak = check(panel, group, "Falar com o leitor de tela quando um feed tiver item novo", "feeds_speak")
        group.AddSpacer(8)
        self.fill()

    def fill(self, select=None):
        self.list.Set(["%s (%s)" % (s.get("title") or s["url"], s["url"]) for s in self.subs])
        if self.subs:
            self.list.SetSelection(select if select is not None and 0 <= select < len(self.subs) else 0)
        self.remove_btn.Enable(bool(self.subs))

    def on_list_key(self, evt):
        if evt.GetKeyCode() == wx.WXK_DELETE:
            self.remove()
            return
        evt.Skip()

    def add(self):
        if self.busy:
            return
        text = self.url.GetValue().strip()
        if not text:
            _say(self.announce, "Digite o endereço do feed ou do site.")
            self.url.SetFocus()
            return
        self.busy = True
        self.add_btn.Enable(False)
        _say(self.announce, "Procurando o feed. Aguarde.")

        def work():
            try:
                outcome = fd.resolve(text, USER_AGENT), None
            except Exception as e:
                outcome = None, e
            wx.CallAfter(self.after_add, *outcome)

        threading.Thread(target=work, daemon=True).start()

    def after_add(self, result, err):
        if not self.dialog:
            return
        self.busy = False
        self.add_btn.Enable(True)
        if err is not None:
            message = _feed_error_text(err)
            i18n.message_box(message, "Feeds RSS", wx.OK | wx.ICON_WARNING, self.dialog)
            self.url.SetFocus()
            return
        url, feed = result
        title = feed.get("title") or url
        if any(s["url"] == url for s in self.subs):
            _say(self.announce, i18n.tr("Você já assina o feed %s.") % title)
            self.fill(select=[s["url"] for s in self.subs].index(url))
            self.list.SetFocus()
            return
        self.subs.append({"url": url, "title": title})
        self.url.SetValue("")
        self.fill(select=len(self.subs) - 1)
        self.list.SetFocus()
        _say(self.announce, i18n.tr("Feed %s assinado, com %d itens. Clique em Salvar para guardar.")
             % (title, len(feed["items"])))

    def remove(self):
        i = self.list.GetSelection()
        if not 0 <= i < len(self.subs):
            return
        title = self.subs[i].get("title") or self.subs[i]["url"]
        ask = i18n.message_box(i18n.tr("Remover o feed %s? Os itens guardados dele também saem.") % title,
                               "Confirmar", wx.YES_NO | wx.ICON_QUESTION, self.dialog)
        if ask != wx.YES:
            return
        del self.subs[i]
        self.fill(select=min(i, len(self.subs) - 1))
        (self.list if self.subs else self.url).SetFocus()
        _say(self.announce, i18n.tr("Feed %s removido. Clique em Salvar para guardar.") % title)

    def values(self):
        return {
            "feeds": self.subs,
            "feeds_check_minutes": fd.CHECK_MINUTES[self.interval.GetSelection()],
            "feeds_notify": self.notify.GetValue(),
            "feeds_sound": self.sound.GetValue(),
            "feeds_speak": self.speak.GetValue(),
        }


# ---------- na janela principal ----------

class FeedsMixin:
    """Verificação dos feeds de tempos em tempos e o aviso de itens novos."""

    @property
    def feed_store(self):
        if getattr(self, "_feed_store", None) is None:
            self._feed_store = fd.FeedStore(os.path.join(data_dir(), "feeds.json"))
        return self._feed_store

    def save_feed_store(self):
        try:
            self.feed_store.save()
        except OSError:
            pass

    def init_feeds(self):
        self.feeds_dialog = None
        self.feeds_checking = False
        self.feeds_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, lambda e: self.check_feeds(), self.feeds_timer)
        self.apply_feeds_timer()
        if self.setting("feeds"):
            wx.CallLater(15000, self.check_feeds)

    def apply_feeds_timer(self):
        minutes = int(self.setting("feeds_check_minutes") or 0)
        if minutes and self.setting("feeds"):
            self.feeds_timer.Start(minutes * 60 * 1000)
        else:
            self.feeds_timer.Stop()

    def apply_feed_settings(self, old_urls):
        """Depois de salvar as Configurações: tira os itens dos feeds removidos e busca os novos."""
        urls = {s["url"] for s in self.setting("feeds") or []}
        self.feed_store.forget(urls)
        self.save_feed_store()
        self.apply_feeds_timer()
        if urls - set(old_urls):
            self.check_feeds()

    def open_feeds(self):
        if self.locked:
            self.restore()
            return
        if self.feeds_dialog:
            self.feeds_dialog.Raise()
            return
        dlg = FeedsDialog(self)
        dlg.ShowModal()
        dlg.Destroy()

    def check_feeds(self, manual=False):
        subs = list(self.setting("feeds") or [])
        if not subs:
            return
        if self.feeds_checking:
            if manual:
                self.announce("Os feeds já estão sendo atualizados.")
            return
        self.feeds_checking = True
        if manual:
            self.announce("Atualizando os feeds.")
        store = self.feed_store

        def work():
            fresh, errors = [], []
            for sub in subs:
                try:
                    data, final = fd.fetch(sub["url"], USER_AGENT)
                    new = store.update(sub["url"], fd.parse_feed(data, final))
                    if new:
                        fresh.append((sub.get("title") or sub["url"], new))
                except Exception as e:
                    store.set_error(sub["url"], str(e) if isinstance(e, fd.FeedError) else
                                    "Não consegui abrir o endereço: %s" % e)
                    errors.append(sub.get("title") or sub["url"])
            wx.CallAfter(self.after_feeds, fresh, errors, manual)

        threading.Thread(target=work, daemon=True).start()

    def after_feeds(self, fresh, errors, manual):
        if not self:
            return
        self.feeds_checking = False
        self.save_feed_store()
        if self.feeds_dialog:
            self.feeds_dialog.after_check()
        if fresh:
            self.notify_feeds(fresh)
        if manual:
            if errors:
                self.announce(i18n.tr("Feeds atualizados. Não consegui abrir: %s.") % ", ".join(errors))
            elif not fresh:
                self.announce("Feeds atualizados. Nenhum item novo.")

    def notify_feeds(self, fresh):
        total = sum(len(items) for _, items in fresh)
        if self.locked:
            # bloqueado: não diz de qual site nem o título
            text = i18n.tr("Itens novos nos feeds")
        elif len(fresh) == 1:
            title, items = fresh[0]
            text = i18n.tr(fd.new_items_text(title, len(items)))
            if len(items) == 1:
                text += ": " + items[0].get("title", "")
        else:
            text = i18n.tr("%d itens novos nos feeds: %s") % (total, ", ".join(t for t, _ in fresh))
        if self.setting("feeds_notify"):
            self.toast("Feeds RSS", text)
        if self.setting("feeds_sound"):
            sounds.play(self.sound_path())
        if self.setting("feeds_speak"):
            speech.speak(text)
        self.SetStatusText(text)
