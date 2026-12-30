"""Testes dos feeds RSS e Atom (sem rede e sem janelas).
Rodar: python test_feeds.py"""
import io
import os
import tempfile
import unittest

import feeds as fd

RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel>
  <title>Martim Alves</title>
  <link>https://exemplo.com/</link>
  <item>
    <title>Tutorial &amp; guia</title>
    <link>https://exemplo.com/tutorial.php?id=1</link>
    <guid>tutorial-1</guid>
    <pubDate>Tue, 09 Dec 2026 12:30:00 +0000</pubDate>
    <description>&lt;p&gt;Resumo &lt;b&gt;curto&lt;/b&gt;&lt;/p&gt;</description>
    <content:encoded><![CDATA[<p>Texto <a href="/x">completo</a></p>]]></content:encoded>
  </item>
  <item>
    <title>Sem guid</title>
    <link>/relativo</link>
  </item>
</channel>
</rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Blog Atom</title>
  <link rel="self" href="https://blog.com/atom.xml"/>
  <link href="https://blog.com/"/>
  <entry>
    <title type="html">Primeiro &lt;em&gt;post&lt;/em&gt;</title>
    <id>urn:post:1</id>
    <link rel="alternate" href="https://blog.com/1"/>
    <updated>2026-12-08T10:00:00Z</updated>
    <summary>Resumo do post</summary>
  </entry>
</feed>"""

PAGE = """<html><head>
<link rel="stylesheet" href="a.css">
<link rel="alternate" type="application/rss+xml" title="Feed do site" href="/feed.php">
</head><body>oi</body></html>"""


class FakeResponse(io.BytesIO):
    def __init__(self, data, url):
        super().__init__(data)
        self.url = url

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_for(pages):
    def opener(request, timeout=0):
        url = request.full_url
        if url not in pages:
            raise OSError("404")
        return FakeResponse(pages[url], url)
    return opener


class Entender(unittest.TestCase):
    def test_rss(self):
        feed = fd.parse_feed(RSS, "https://exemplo.com/feed.php")
        self.assertEqual(feed["title"], "Martim Alves")
        self.assertEqual(len(feed["items"]), 2)
        first, second = feed["items"]
        self.assertEqual(first["id"], "tutorial-1")
        self.assertEqual(first["title"], "Tutorial & guia")
        self.assertIn("completo", first["summary"])     # content:encoded tem preferência
        self.assertRegex(first["date"], r"^2026-12-09 \d\d:30$")
        self.assertEqual(second["link"], "https://exemplo.com/relativo")
        self.assertEqual(second["id"], "/relativo")

    def test_atom(self):
        feed = fd.parse_feed(ATOM)
        self.assertEqual(feed["title"], "Blog Atom")
        self.assertEqual(feed["link"], "https://blog.com/")
        item = feed["items"][0]
        self.assertEqual(item["title"], "Primeiro post")
        self.assertEqual(item["link"], "https://blog.com/1")
        self.assertEqual(item["summary"], "Resumo do post")

    def test_nao_e_feed(self):
        with self.assertRaises(fd.FeedError):
            fd.parse_feed(b"<html><body>oi</body></html>")
        with self.assertRaises(fd.FeedError):
            fd.parse_feed(b"isso nem e xml")

    def test_recusa_entidades(self):
        evil = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><rss><channel><title>&a;</title></channel></rss>'
        with self.assertRaises(fd.FeedError):
            fd.parse_feed(evil)

    def test_datas(self):
        self.assertEqual(fd.parse_date(""), "")
        self.assertRegex(fd.parse_date("2026-12-08T10:00:00.123+00:00"), r"^2026-12-0\d \d\d:00$")
        self.assertEqual(fd.format_date("2026-12-09 14:30"), "09/12/2026 14:30")
        self.assertEqual(fd.format_date("2026-12-09 00:00"), "09/12/2026")


class Endereco(unittest.TestCase):
    def test_normalizar(self):
        self.assertEqual(fd.normalize_url("exemplo.com/feed"), "https://exemplo.com/feed")
        self.assertEqual(fd.normalize_url("feed://exemplo.com/rss"), "https://exemplo.com/rss")
        with self.assertRaises(fd.FeedError):
            fd.normalize_url("file:///c:/segredo.txt")
        with self.assertRaises(fd.FeedError):
            fd.normalize_url("   ")

    def test_achar_feed_na_pagina(self):
        links = fd.discover_feed_links(PAGE, "https://exemplo.com/")
        self.assertEqual(links, [("Feed do site", "https://exemplo.com/feed.php")])

    def test_assinar_pelo_site(self):
        opener = opener_for({"https://exemplo.com/": PAGE.encode(),
                             "https://exemplo.com/feed.php": RSS})
        url, feed = fd.resolve("exemplo.com/", opener=opener)
        self.assertEqual(url, "https://exemplo.com/feed.php")
        self.assertEqual(feed["title"], "Martim Alves")

    def test_site_sem_feed(self):
        opener = opener_for({"https://semfeed.com/": b"<html></html>"})
        with self.assertRaises(fd.FeedError):
            fd.resolve("https://semfeed.com/", opener=opener)


class Guardar(unittest.TestCase):
    def test_primeira_vez_nao_avisa(self):
        items, fresh = fd.merge_items([], [{"id": "a", "title": "A"}], first_time=True)
        self.assertEqual(fresh, [])
        self.assertFalse(items[0]["read"])

    def test_novos_e_lidos(self):
        old = [{"id": "a", "title": "A", "read": True, "date": "2026-12-01 10:00"}]
        new = [{"id": "b", "title": "B", "date": "2026-12-09 10:00"},
               {"id": "a", "title": "A editado", "date": "2026-12-01 10:00"}]
        items, fresh = fd.merge_items(old, new)
        self.assertEqual([i["id"] for i in fresh], ["b"])
        self.assertEqual([i["id"] for i in items], ["b", "a"])
        self.assertTrue(items[1]["read"])
        self.assertEqual(items[1]["title"], "A editado")
        self.assertEqual(fd.unread_count(items), 1)

    def test_arquivo(self):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "feeds.json")
        store = fd.FeedStore(path)
        url = "https://exemplo.com/feed.php"
        self.assertEqual(store.update(url, fd.parse_feed(RSS, url)), [])
        store.set_read(url, ["tutorial-1"])
        store.save()
        again = fd.FeedStore(path)
        self.assertEqual(fd.unread_count(again.items(url)), 1)
        again.mark_all_read(url)
        self.assertEqual(fd.unread_count(again.items(url)), 0)
        again.forget(set())
        self.assertEqual(again.items(url), [])

    def test_textos(self):
        self.assertEqual(fd.feed_label("Site", 0), "Site, nenhum não lido")
        self.assertEqual(fd.feed_label("Site", 1), "Site, 1 não lido")
        self.assertEqual(fd.new_items_text("Site", 3), "Site: 3 itens novos")
        self.assertEqual(fd.check_label(60), "A cada hora")
        self.assertEqual(fd.check_label(0), "Não verificar sozinho")


if __name__ == "__main__":
    unittest.main()
