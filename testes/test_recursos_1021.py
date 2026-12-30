"""Testes de adiar mensagem, aviso de golpe, código de verificação, boleto, aguardando
resposta, podcasts e corretor (sem rede). Rodar: python -m unittest discover -s testes"""
import datetime
import io
import os
import tempfile
import threading
import unittest

import boleto
import codes
import feeds as fd
import followup
import i18n
import mail_core as mc
import outbox
import podcast
import scam
import snooze
import spellcheck as sc
from pending_store import PendingStore


def bank_line(value, factor, bank="001", free="0500940144816060680935031"):
    """Monta uma linha digitável válida."""
    tail = "%04d%010d" % (factor, value)
    dv = boleto._mod11_bank(bank + "9" + tail + free)
    f1, f2, f3 = bank + "9" + free[:5], free[5:15], free[15:]
    return "".join(f + str(boleto.mod10(f)) for f in (f1, f2, f3)) + str(dv) + tail


class Golpe(unittest.TestCase):
    def test_nome_e_endereco(self):
        self.assertIn("aviso@bb-seguro.xyz", scam.sender_warning('"Banco do Brasil" <aviso@bb-seguro.xyz>'))
        self.assertIn("Itaú", scam.sender_warning("ITAÚ Unibanco <a@itau.com.br.golpe.net>"))
        self.assertTrue(scam.sender_warning('"suporte@nubank.com.br" <x@golpe.net>'))
        for ok in ("Banco do Brasil <x@email.bb.com.br>", "Receita Federal <x@rfb.gov.br>", "Ana <ana@gmail.com>",
                   "x@golpe.net", '"ana@gmail.com" <ana@gmail.com>', "", "Caixa de Som Loja <x@loja.com.br>"):
            self.assertEqual(scam.sender_warning(ok), "", ok)

    def test_links(self):
        self.assertTrue(scam.link_warning("www.bb.com.br", "https://golpe.net/bb"))
        self.assertTrue(scam.link_warning("https://bb.com.br/entrar", "https://bb.com.br.golpe.net/"))
        self.assertTrue(scam.link_warning("Clique aqui", "http://200.1.2.3/x"))
        for text, url in (("Clique aqui", "https://golpe.net"), ("bb.com.br", "https://www.bb.com.br/x"),
                          ("www.loja.com.br", "https://u1.ct.sendgrid.net/ls/click"),
                          ("Veja em bb.com.br hoje", "https://outro.com"),
                          ("bb.com.br", "https://x.safelinks.protection.outlook.com/?url=https%3A%2F%2Fbb.com.br")):
            self.assertEqual(scam.link_warning(text, url), "", (text, url))
        self.assertTrue(scam.link_warning(
            "bb.com.br", "https://x.safelinks.protection.outlook.com/?url=https%3A%2F%2Fgolpe.net"))

    def test_link_do_banco_no_site_do_golpista(self):
        self.assertTrue(scam.link_warning("www.bradesco.com.br", "https://golpe.net/x", "golpe.net"))
        self.assertEqual(scam.link_warning("loja.com.br", "https://click.agencia.com/x", "agencia.com"), "")

    def test_mensagem(self):
        warnings, risky = scam.check({"from": "Bradesco <x@golpe.net>", "links": [("bradesco.com.br", "https://golpe.net")]})
        self.assertEqual(len(warnings), 2)
        self.assertIn("https://golpe.net", risky)
        self.assertTrue(scam.check({"from": "BB <x@bb.com.br>", "auth_results": "mx; dmarc=fail"})[0])
        self.assertEqual(scam.check({"from": "BB <x@bb.com.br>", "auth_results": "mx; dmarc=pass"}), ([], {}))


class Codigo(unittest.TestCase):
    def test_acha(self):
        for subject, body, code in (
                ("Seu código é 482913", "", "482913"), ("482913 é o seu código de verificação", "", "482913"),
                ("Confirme o acesso", "Use o código de segurança abaixo:\n\n482 913\n\nVale 10 minutos", "482913"),
                ("Google", "G-551234 is your Google verification code.", "551234"),
                ("Steam", "Your login code is\nR7K2P", "R7K2P"),
                ("Oi", "Tu código de verificación: 1234", "1234")):
            self.assertEqual(codes.find_code(subject, body), code, subject)

    def test_nao_inventa(self):
        for subject, body in (("Promoção", "Use o código 20262026 e ganhe desconto"), ("Oi", "Ligue 11 98765-4321"),
                              ("Pedido 123456", "O código de rastreio é 99887766"), ("Reunião", "Em 2026, às 1400"),
                              ("Fatura", "Seu código do cliente é 445566")):
            self.assertEqual(codes.find_code(subject, body), "", (subject, body))

    def test_fala(self):
        self.assertEqual(codes.spoken("482"), "4 8 2")


class Boleto(unittest.TestCase):
    today = datetime.date(2026, 12, 30)

    def test_banco(self):
        line = bank_line(12345, 1000 + (datetime.date(2027, 1, 10) - datetime.date(2025, 2, 22)).days)
        shown = boleto.parse_bank(line, self.today)["line"]
        for text in (line, shown, "Banco 001-9 " + shown + " Pague até", shown.replace(" ", "\n")):
            found = boleto.find(text, self.today)
            self.assertEqual(len(found), 1, text)
            self.assertEqual((found[0]["digits"], found[0]["cents"], found[0]["due"], found[0]["issuer"]),
                             (line, 12345, datetime.date(2027, 1, 10), "Banco do Brasil"))

    def test_linha_conhecida(self):
        # exemplo público da documentação do Banco do Brasil
        found = boleto.parse_bank("00190500954014481606906809350314337370000000100", datetime.date(2007, 12, 1))
        self.assertEqual((found["cents"], found["due"]), (100, datetime.date(2007, 12, 31)))

    def test_digito_errado(self):
        line = bank_line(12345, 1700)
        self.assertEqual(boleto.find(line[:-1] + str((int(line[-1]) + 1) % 10)), [])
        self.assertEqual(boleto.find("1" * 47), [])

    def test_conta_de_luz(self):
        for ident, dv in (("6", boleto.mod10), ("8", boleto._mod11_tax)):
            rest = "00000018790" + "0040" + "1234567890123456789012345"
            code = "83" + ident + str(dv("83" + ident + rest)) + rest
            digits = "".join(code[i:i + 11] + str(dv(code[i:i + 11])) for i in range(0, 44, 11))
            found = boleto.find("Vencimento: 05/01/2027\n" + boleto.parse_tax(digits)["line"])
            self.assertEqual((found[0]["cents"], found[0]["due"]), (18790, datetime.date(2027, 1, 5)))

    def test_textos(self):
        self.assertEqual(boleto.money(123456789), "R$ 1.234.567,89")
        self.assertIn("vencido", boleto.due_text(datetime.date(2026, 12, 29), self.today))
        now = datetime.datetime(2026, 12, 30, 10)
        self.assertEqual(boleto.reminder_start(datetime.date(2027, 1, 10), now), datetime.datetime(2027, 1, 9, 9))
        self.assertEqual(boleto.reminder_start(datetime.date(2026, 12, 31), now), datetime.datetime(2026, 12, 31, 9))
        self.assertGreater(boleto.reminder_start(self.today, now), now)


class FakeImap:
    """Servidor de mentira: pastas com {uid: cabeçalhos}."""

    def __init__(self):
        self.boxes = {"INBOX": {"1": {"Message-ID": "<a@x>", "From": "Ana <ana@x.com>", "Subject": "Oi",
                                       "Date": "Tue, 29 Dec 2026 10:00:00 +0000"}}}
        self.flags, self.next, self.box, self.fail_move = {}, 10, None, False

    def noop(self):
        return "OK", []

    def list(self):
        return "OK", [('(\\HasNoChildren) "/" "%s"' % n).encode() for n in self.boxes]

    def create(self, name):
        self.boxes[name.strip('"')] = {}
        return "OK", []

    def select(self, name):
        self.box = name.strip('"')
        return ("OK", []) if self.box in self.boxes else ("NO", [])

    def uid(self, command, *args):
        box = self.boxes[self.box]
        if command == "MOVE":
            if self.fail_move:
                raise mc.MailError("falhou")
            dest = self.boxes[args[1].strip('"')]
            for u in args[0].split(","):
                dest[str(self.next)] = box.pop(u)
                self.next += 1
        elif command == "STORE":
            self.flags[args[0]] = args[1]
        elif command == "SEARCH":
            if args[1] == "ALL":
                return "OK", [" ".join(box).encode()]
            wanted = args[3].strip('"')
            return "OK", [" ".join(u for u, h in box.items() if wanted in h.get(args[2], "")).encode()]
        elif command == "FETCH":
            out = []
            for u in args[0].split(","):
                head = "".join("%s: %s\r\n" % kv for kv in box[u].items()).encode() + b"\r\n"
                out += [(b"1 (UID %s FLAGS () BODY[HEADER] {%d}" % (u.encode(), len(head)), head), b")"]
            return "OK", out
        return "OK", []


def fake_client():
    client = mc.MailClient("eu@x.com", "s", "imap.x.com", 993, "smtp.x.com", 465)
    client.imap, client.can_move = FakeImap(), True
    client.list_folders()
    return client


class Adiar(unittest.TestCase):
    def test_ida_e_volta(self):
        client, noted = fake_client(), []
        client.snooze("INBOX", ["1"], snooze.FOLDER, noted.extend)
        self.assertEqual(noted, ["<a@x>"])
        self.assertEqual(client.imap.boxes["INBOX"], {})
        self.assertEqual(len(client.imap.boxes["Adiadas"]), 1)
        uid = client.unsnooze(snooze.FOLDER, "<a@x>")
        self.assertIn(uid, client.imap.boxes["INBOX"])
        self.assertIn("-FLAGS", client.imap.flags.values())      # volta como não lida
        self.assertIsNone(client.unsnooze(snooze.FOLDER, "<a@x>"))

    def test_sem_identificacao_nao_move(self):
        client = fake_client()
        del client.imap.boxes["INBOX"]["1"]["Message-ID"]
        with self.assertRaises(mc.MailError):
            client.snooze("INBOX", ["1"], snooze.FOLDER, self.fail)
        self.assertIn("1", client.imap.boxes["INBOX"])

    def test_horarios(self):
        for day in range(1, 29):
            for hour in (0, 9, 18, 21, 23):
                now = datetime.datetime(2026, 12, day, hour, 30)
                options = snooze.choices(now)
                self.assertTrue(all(m > now for _, m in options))
                moments = [m for _, m in options]
                self.assertEqual(len(moments), len(set(moments)), now)
        names = dict(snooze.choices(datetime.datetime(2026, 12, 30, 10)))      # quarta-feira
        self.assertEqual(names["Segunda-feira"], datetime.datetime(2027, 1, 4, 9))
        self.assertEqual(names["Sábado"], datetime.datetime(2027, 1, 2, 9))

    def test_lista_guardada(self):
        path = os.path.join(tempfile.mkdtemp(), "x.json")
        store = PendingStore(path)
        item = store.add("Eu@x.com", 100, subject="Oi")
        self.assertEqual(store.due(["eu@x.com"], now=99), [])
        self.assertEqual(store.due(["outra@x.com"], now=101), [])
        self.assertEqual(len(PendingStore(path).due(["eu@x.com"], now=101)), 1)
        store.retry_later(item["id"], now=101)
        self.assertEqual(store.due(["eu@x.com"], now=102), [])
        store.remove(item["id"])
        self.assertEqual(PendingStore(path).items, [])


class Resposta(unittest.TestCase):
    def test_procura(self):
        client = fake_client()
        box = client.imap.boxes["INBOX"]
        ask = ("<m@eu>", ["bia@x.com"], "Proposta", 0)
        self.assertFalse(client.has_reply(*ask))
        box["2"] = {"From": "eu@x.com", "References": "<m@eu>", "Subject": "Re: Proposta"}
        self.assertFalse(client.has_reply(*ask))         # a minha própria cobrança não conta
        box["3"] = {"From": "Bia <bia@x.com>", "Subject": "RES: Proposta", "Date": "Tue, 29 Dec 2026 10:00:00 +0000"}
        self.assertTrue(client.has_reply(*ask))          # sem References: mesmo remetente e assunto
        self.assertFalse(client.has_reply("<m@eu>", ["bia@x.com"], "Proposta", 4e9))   # mensagem antiga
        box["4"] = {"From": "Outra <o@y.com>", "In-Reply-To": "<m@eu>", "Subject": "x"}
        self.assertTrue(client.has_reply("<m@eu>", ["bia@x.com"], "Proposta", 4e9))

    def test_chegou_na_hora(self):
        item = {"recipients": ["Bia@x.com"], "subject": "Proposta"}
        self.assertTrue(followup.answers(item, {"from_raw": "Bia <bia@x.com>", "subject": "Re: Proposta"}))
        self.assertFalse(followup.answers(item, {"from_raw": "Bia <bia@x.com>", "subject": "Outra coisa"}))

    def test_agendada_lembra_o_prazo(self):
        store = outbox.Scheduled(tempfile.mkdtemp())
        store.add("eu@x.com", {"to": "a@x.com"}, 1, None, 3)
        self.assertEqual(outbox.Scheduled(store.folder).items[0]["follow_days"], 3)


class Podcast(unittest.TestCase):
    def test_feed(self):
        rss = b"""<rss xmlns:i="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel><title>P</title>
        <item><title>Um</title><guid>1</guid><i:duration>1:02:03</i:duration>
        <enclosure url="/ep.mp3?x=1" type="audio/mpeg" length="1"/></item>
        <item><title>Foto</title><guid>2</guid><enclosure url="/a.jpg" type="image/jpeg"/></item></channel></rss>"""
        items = fd.parse_feed(rss, "https://p.com/feed")["items"]
        self.assertEqual((items[0]["audio"], items[0]["duration"]), ("https://p.com/ep.mp3?x=1", 3723))
        self.assertEqual(items[1]["audio"], "")
        kept, _ = fd.merge_items([dict(items[0], position=90, read=True)], items)
        self.assertEqual(next(i for i in kept if i["id"] == "1")["position"], 90)

    def test_textos(self):
        self.assertEqual(podcast.clock(3723), "1:02:03")
        self.assertEqual(podcast.spoken_time(61), "1 minuto, 1 segundo")
        self.assertEqual(podcast.file_name("Ep: 1/2", "https://x/a.m4a?b"), "Ep_ 1_2.m4a")

    def test_baixar(self):
        class Response(io.BytesIO):
            headers = {"Content-Length": "5"}
        path = os.path.join(tempfile.mkdtemp(), "e.mp3")
        self.assertTrue(podcast.download("https://x/e.mp3", path, "t", opener=lambda r, timeout: Response(b"12345")))
        with self.assertRaises(OSError):
            podcast.download("https://x/e.mp3", path + "2", "t", opener=lambda r, timeout: Response(b"123"))
        self.assertEqual(os.listdir(os.path.dirname(path)), ["e.mp3"])


class Corretor(unittest.TestCase):
    def test_so_o_que_a_pessoa_escreveu(self):
        text = "Oi\n\nEm 01/01/2026, Ana <a@x> escreveu:\n> erru"
        self.assertEqual(sc.own_part(text), "Oi\n\n")

    def test_idioma(self):
        self.assertEqual(sc.pick_language("", "pt", ["en-US", "pt-BR"]), "pt-BR")
        self.assertEqual(sc.pick_language("en-US", "pt", ["en-US", "pt-BR"]), "en-US")
        self.assertEqual(sc.pick_language("", "es", ["es-MX"]), "es-MX")
        self.assertEqual(sc.pick_language("", "pt", []), "")

    def test_corretor_do_windows(self):
        try:
            if "pt-BR" not in sc.languages():
                self.skipTest("sem português do Brasil neste Windows")
        except sc.SpellError:
            self.skipTest("sem corretor neste Windows")
        checker = sc.Checker("pt-BR")
        text = "Olá 😀 a mensajem de www.xptoo.com"
        start, end, word, _ = checker.errors(text)[0]
        self.assertEqual((len(checker.errors(text)), word, start), (1, "mensajem", sc.units("Olá 😀 a ")))
        self.assertIn("mensagem", checker.suggest(word))


class Traducoes(unittest.TestCase):
    def test_marcadores_iguais(self):
        for lang in ("en", "es"):
            for source, target in i18n._TEXT[lang].items():
                if source in ("Adiada para %s.", "Tempo: %s, de um total de %s") or "adiad" in source.lower():
                    self.assertEqual(source.count("%"), target.count("%"), source)


if __name__ == "__main__":
    unittest.main()
