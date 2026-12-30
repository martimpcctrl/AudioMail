"""Tocador de podcasts dos feeds RSS, com o reprodutor de mídia do próprio Windows.

Espaço toca e pausa; setas para os lados voltam 15 e avançam 30 segundos; setas para cima
e para baixo mudam o volume; T fala o tempo. O ponto onde parou fica guardado no item.
"""
import os
import re
import threading
import urllib.parse
import urllib.request

import wx
import wx.media

import i18n
import message_text as mt
import speech
from common import set_name

BACK, FORWARD = 15, 30
SPEEDS = (0.75, 1.0, 1.25, 1.5, 1.75, 2.0)
MAX_DOWNLOAD = 1024 * 1024 * 1024
LOAD_MS = 45000


def clock(seconds):
    seconds = max(0, int(seconds))
    h, m, s = seconds // 3600, seconds // 60 % 60, seconds % 60
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def spoken_time(seconds):
    seconds = max(0, int(seconds))
    parts = []
    for n, one, many in ((seconds // 3600, "1 hora", "%d horas"), (seconds // 60 % 60, "1 minuto", "%d minutos"),
                         (seconds % 60, "1 segundo", "%d segundos")):
        if n:
            parts.append(i18n.tr(one) if n == 1 else i18n.tr(many) % n)
    return ", ".join(parts) or i18n.tr("%d segundos") % 0


def file_name(title, url):
    ext = os.path.splitext(urllib.parse.urlsplit(url).path)[1].lower()
    if ext not in (".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".mp4"):
        ext = ".mp3"
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title or "").strip(" .")[:120]
    return (name or i18n.tr("Episódio")) + ext


def download(url, path, user_agent, progress=lambda done, total: None, stop=lambda: False,
             opener=urllib.request.urlopen):
    """Baixa para ``path``; se parar no meio, não deixa arquivo pela metade. True se terminou."""
    if not mt.is_safe_link(url):
        raise ValueError(i18n.tr("Este link não pode ser aberto."))
    part = path + ".part"
    try:
        request = urllib.request.Request(url, headers={"User-Agent": user_agent})
        with opener(request, timeout=30) as response, open(part, "wb") as f:
            total, done = int(response.headers.get("Content-Length") or 0), 0
            while True:
                if stop():
                    return False
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_DOWNLOAD:
                    raise ValueError(i18n.tr("O episódio é grande demais."))
                f.write(chunk)
                progress(done, total)
        if total and done < total:
            raise OSError(i18n.tr("A conexão caiu antes do fim."))
        os.replace(part, path)
        return True
    finally:
        if os.path.exists(part):
            os.remove(part)


class PlayerDialog(wx.Dialog):
    """``save_position(segundos)`` guarda onde parou (0 quando o episódio termina)."""

    def __init__(self, parent, title, url, announce, position=0, save_position=None):
        super().__init__(parent, title=i18n.tr("Tocar episódio"))
        self.announce, self.start_at, self.save_position = announce, position, save_position
        self.loaded = self.wants_play = self.ended = False
        sizer = wx.BoxSizer(wx.VERTICAL)
        text = wx.StaticText(self, label=title)
        text.Wrap(460)
        sizer.Add(text, 0, wx.ALL, 10)
        self.time = wx.StaticText(self, label=i18n.tr("Carregando o episódio."))
        sizer.Add(self.time, 0, wx.LEFT | wx.RIGHT, 10)
        self.media = wx.media.MediaCtrl(self, size=(1, 1), szBackend=wx.media.MEDIABACKEND_WMP10)
        self.media.DisableFocusFromKeyboard()
        sizer.Add(self.media)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.play_btn = wx.Button(self, label=i18n.tr("Pausar"))
        for b, handler in ((self.play_btn, lambda e: self.toggle()),
                           (wx.Button(self, label=i18n.tr("Voltar 15 segundos")), lambda e: self.jump(-BACK)),
                           (wx.Button(self, label=i18n.tr("Avançar 30 segundos")), lambda e: self.jump(FORWARD))):
            b.Bind(wx.EVT_BUTTON, handler)
            row.Add(b, 0, wx.RIGHT, 8)
        sizer.Add(row, 0, wx.ALL, 10)
        label = i18n.tr("Velocidade")
        sizer.Add(wx.StaticText(self, label=label), 0, wx.LEFT, 10)
        self.speed = set_name(wx.Choice(self, choices=[("%gx" % s).replace(".", ",") for s in SPEEDS]), label)
        self.speed.SetSelection(SPEEDS.index(1.0))
        self.speed.Bind(wx.EVT_CHOICE, lambda e: self.media.SetPlaybackRate(SPEEDS[self.speed.GetSelection()]))
        sizer.Add(self.speed, 0, wx.LEFT | wx.RIGHT, 10)
        sizer.Add(wx.StaticText(self, label=i18n.tr(
            "Espaço toca e pausa. Setas para os lados voltam e avançam. Setas para cima e para baixo "
            "mudam o volume. T fala o tempo.")), 0, wx.ALL, 10)
        sizer.Add(wx.Button(self, wx.ID_CANCEL, i18n.tr("Fechar")), 0, wx.LEFT | wx.BOTTOM, 10)
        self.SetSizerAndFit(sizer)
        self.CentreOnParent()
        self.timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, lambda e: self.tick(), self.timer)
        self.Bind(wx.EVT_CHAR_HOOK, self.on_key)
        self.Bind(wx.media.EVT_MEDIA_LOADED, self.on_loaded, self.media)
        self.Bind(wx.media.EVT_MEDIA_FINISHED, self.on_finished, self.media)
        self.play_btn.SetFocus()
        self.giving_up = wx.CallLater(LOAD_MS, self.on_failed)
        self.announce("Carregando o episódio.")
        if not mt.is_safe_link(url) or not self.media.LoadURI(url):
            wx.CallAfter(self.on_failed)

    # ---- carregar ----
    def on_loaded(self, evt=None):
        if self.loaded:
            return
        self.loaded = self.wants_play = True
        self.giving_up.Stop()
        self.media.Play()
        if self.start_at > 5:
            self.media.Seek(int(self.start_at * 1000))
            self.announce(i18n.tr("Continuando de %s.") % spoken_time(self.start_at))
        self.timer.Start(1000)
        self.tick()

    def on_failed(self):
        if not self or self.loaded or not self.IsModal():
            return
        self.giving_up.Stop()
        i18n.message_box("Não consegui tocar este episódio. Confira a internet, ou use Baixar episódio "
                         "e abra o arquivo no seu tocador.", "Tocar episódio", wx.OK | wx.ICON_WARNING, self)
        self.EndModal(wx.ID_CANCEL)

    def on_finished(self, evt=None):
        self.ended, self.wants_play = True, False
        self.play_btn.SetLabel(i18n.tr("Tocar"))
        self.announce("O episódio terminou.")

    # ---- controles ----
    def toggle(self):
        if not self.loaded:
            return
        if self.wants_play:
            self.media.Pause()
        else:
            if self.ended:
                self.media.Seek(0)
                self.ended = False
            self.media.Play()
        self.wants_play = not self.wants_play
        self.play_btn.SetLabel(i18n.tr("Pausar") if self.wants_play else i18n.tr("Tocar"))
        self.tick()

    def jump(self, seconds):
        if self.loaded:
            length = self.media.Length()
            target = max(0, self.media.Tell() + seconds * 1000)
            self.media.Seek(min(target, max(0, length - 1000)) if length > 0 else target)
            self.ended = False
            self.tick()

    def volume(self, step):
        value = min(1.0, max(0.0, self.media.GetVolume() + step))
        self.media.SetVolume(value)
        speech.speak(i18n.tr("Volume %d") % round(value * 100), interrupt=True)

    def say_time(self):
        if self.loaded:
            speech.speak(i18n.tr("Tempo: %s, de um total de %s") % (spoken_time(self.media.Tell() / 1000),
                                                spoken_time(self.media.Length() / 1000)), interrupt=True)

    def tick(self):
        self.time.SetLabel("%s / %s" % (clock(self.media.Tell() / 1000), clock(self.media.Length() / 1000)))

    def on_key(self, evt):
        key, focus = evt.GetKeyCode(), wx.Window.FindFocus()
        if evt.HasAnyModifiers():
            evt.Skip()
        elif key == wx.WXK_SPACE and (focus is self.play_btn or not isinstance(focus, wx.Button)):
            self.toggle()
        elif key == ord("T"):
            self.say_time()
        elif focus is self.speed and key != wx.WXK_SPACE:
            evt.Skip()          # na velocidade, as setas escolhem a velocidade
        elif key == wx.WXK_LEFT:
            self.jump(-BACK)
        elif key == wx.WXK_RIGHT:
            self.jump(FORWARD)
        elif key == wx.WXK_UP:
            self.volume(0.1)
        elif key == wx.WXK_DOWN:
            self.volume(-0.1)
        else:
            evt.Skip()

    def Destroy(self):
        self.timer.Stop()
        self.giving_up.Stop()
        if self.loaded:
            if self.save_position:
                self.save_position(0 if self.ended else int(self.media.Tell() / 1000))
            self.media.Stop()
        return super().Destroy()


def download_dialog(parent, title, url, user_agent, announce):
    """Pergunta onde salvar e baixa, com andamento e Cancelar."""
    dlg = wx.FileDialog(parent, i18n.tr("Baixar episódio"), defaultFile=file_name(title, url),
                        style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT)
    path = dlg.GetPath() if dlg.ShowModal() == wx.ID_OK else None
    dlg.Destroy()
    if not path:
        return
    state = {"done": 0, "total": 0, "stop": False, "end": None}
    bar = wx.ProgressDialog(i18n.tr("Baixar episódio"), i18n.tr("Baixando o episódio."), 100, parent,
                            wx.PD_APP_MODAL | wx.PD_CAN_ABORT)

    def work():
        try:
            ok = download(url, path, user_agent, lambda d, t: state.update(done=d, total=t),
                          lambda: state["stop"])
            state["end"] = (ok, None)
        except Exception as e:
            state["end"] = (False, e)

    threading.Thread(target=work, daemon=True).start()
    while state["end"] is None:
        wx.MilliSleep(100)
        if state["total"]:
            go_on, _ = bar.Update(min(99, state["done"] * 100 // state["total"]))
        else:
            go_on, _ = bar.Pulse()
        if not go_on:
            state["stop"] = True
            break
    bar.Destroy()
    if state["stop"]:
        announce("Download cancelado.")
    elif state["end"][1] is not None:
        i18n.message_box(i18n.tr("Não consegui baixar o episódio: %s") % state["end"][1], "Baixar episódio",
                         wx.OK | wx.ICON_ERROR, parent)
    else:
        announce("Episódio baixado.", box=True)
