"""Lista guardada num arquivo JSON, usada por Adiar mensagem e Aguardando resposta. Sem interface.
Segura entre threads: as mensagens são movidas fora da janela principal."""
import json
import os
import threading
import time
import uuid

RETRY_SECONDS = 5 * 60


class PendingStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self._items = []
        try:
            with open(path, encoding="utf-8") as f:
                self._items = [it for it in json.load(f) if isinstance(it, dict) and "id" in it and "when" in it]
        except (OSError, ValueError, TypeError):
            pass

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._items, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    @property
    def items(self):
        with self.lock:
            return sorted((dict(it) for it in self._items), key=lambda it: it["when"])

    def add(self, account, when, **data):
        item = dict(data, id=uuid.uuid4().hex, account=account, when=float(when), retry_at=0)
        with self.lock:
            self._items.append(item)
            self._save()
        return dict(item)

    def update(self, ident, **data):
        with self.lock:
            for it in self._items:
                if it["id"] == ident:
                    it.update(data)
            self._save()

    def remove(self, ident):
        with self.lock:
            self._items = [it for it in self._items if it["id"] != ident]
            self._save()

    def clear(self):
        with self.lock:
            self._items = []
            self._save()

    def due(self, accounts, now=None):
        """Os que já venceram, das contas conectadas e fora da espera de nova tentativa."""
        now = time.time() if now is None else now
        accounts = {a.lower() for a in accounts}
        return [it for it in self.items if it["when"] <= now and it.get("retry_at", 0) <= now
                and it.get("account", "").lower() in accounts]

    def retry_later(self, ident, now=None):
        self.update(ident, retry_at=(time.time() if now is None else now) + RETRY_SECONDS)
