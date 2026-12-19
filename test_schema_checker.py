"""Tests for schema_checker. Run with:  python -m unittest -v"""
import io
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import schema_checker as sc


def page(*blocks, body=""):
    scripts = "".join('<script type="application/ld+json">%s</script>' % b for b in blocks)
    return "<html><head>%s</head><body>%s</body></html>" % (scripts, body)


def msgs(report, level=None):
    return [f.message for f in report.findings if level is None or f.level == level]


GOOD_PRODUCT = json.dumps({
    "@context": "https://schema.org", "@type": "Product", "name": "Desk lamp",
    "image": "https://example.com/lamp.jpg", "description": "A lamp", "brand": {"@type": "Brand", "name": "Lumo"},
    "sku": "L-1",
    "offers": {"@type": "Offer", "price": "49.00", "priceCurrency": "AED", "availability": "https://schema.org/InStock"},
})


class ExtractTests(unittest.TestCase):
    def test_jsonld_single_list_and_bad_json(self):
        html = page('{"@context":"https://schema.org","@type":"Person","name":"A"}',
                    '[{"@type":"WebSite"},{"@type":"Person"}]',
                    '{"@type": "Product", }')
        objs, errors, micro = sc.extract(html)
        self.assertEqual(len(objs), 3)
        self.assertEqual(len(errors), 1)
        self.assertIn("not valid JSON", errors[0])
        self.assertEqual(micro, [])

    def test_microdata_nested(self):
        html = """
        <div itemscope itemtype="https://schema.org/Product">
          <h1 itemprop="name">Desk <b>lamp</b></h1>
          <img itemprop="image" src="https://example.com/lamp.jpg">
          <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
            <meta itemprop="priceCurrency" content="AED">
            <span itemprop="price">49.00</span>
          </div>
        </div>"""
        _, _, micro = sc.extract(html)
        self.assertEqual(len(micro), 1)
        item = micro[0]
        self.assertEqual(item["@type"], "Product")
        self.assertEqual(item["name"], "Desk lamp")
        self.assertEqual(item["image"], "https://example.com/lamp.jpg")
        self.assertEqual(item["offers"]["@type"], "Offer")
        self.assertEqual(item["offers"]["price"], "49.00")
        self.assertEqual(item["offers"]["priceCurrency"], "AED")


class ValidateTests(unittest.TestCase):
    def test_good_product_has_no_errors(self):
        r = sc.check_html("t", page(GOOD_PRODUCT))
        self.assertEqual(r.errors, 0, msgs(r))
        self.assertEqual(r.warnings, 0, msgs(r))
        self.assertIn("Product", r.types)
        self.assertIn("Offer", r.types)

    def test_product_missing_required(self):
        r = sc.check_html("t", page('{"@context":"https://schema.org","@type":"Product"}'))
        errs = msgs(r, "error")
        self.assertTrue(any('"name"' in m for m in errs))
        self.assertTrue(any('"offers" or "review" or "aggregateRating"' in m for m in errs))

    def test_missing_context(self):
        r = sc.check_html("t", page('{"@type":"Person","name":"A"}'))
        self.assertTrue(any("@context" in m for m in msgs(r, "error")))

    def test_graph_and_aliases(self):
        data = {"@context": "https://schema.org", "@graph": [
            {"@type": "BlogPosting", "headline": "Hi", "image": "https://e.com/i.jpg",
             "datePublished": "2026-12-19", "dateModified": "2026-12-19T10:00:00+04:00",
             "author": {"@type": "Person", "name": "Baqar"}},
            {"@type": "BreadcrumbList", "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "Home", "item": "https://e.com/"},
                {"@type": "ListItem", "position": 2, "name": "Blog"}]},
        ]}
        r = sc.check_html("t", page(json.dumps(data)))
        self.assertEqual(r.errors, 0, msgs(r))
        self.assertIn("BlogPosting", r.types)
        self.assertIn("ListItem", r.types)

    def test_breadcrumb_item_missing_position(self):
        data = {"@context": "https://schema.org", "@type": "BreadcrumbList",
                "itemListElement": [{"@type": "ListItem", "name": "Home"}]}
        r = sc.check_html("t", page(json.dumps(data)))
        self.assertTrue(any('"position"' in m for m in msgs(r, "error")))

    def test_dates_and_relative_urls(self):
        data = {"@context": "https://schema.org", "@type": "Article", "headline": "x",
                "datePublished": "19/12/2026", "image": "/img/a.jpg", "author": {"@type": "Person", "name": "A"},
                "dateModified": "2026-12-19"}
        r = sc.check_html("t", page(json.dumps(data)))
        warns = msgs(r, "warning")
        self.assertTrue(any("ISO 8601" in m for m in warns))
        self.assertTrue(any("relative URL" in m for m in warns))

    def test_faq_note_and_nested_answer(self):
        data = {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
            {"@type": "Question", "name": "Q?", "acceptedAnswer": {"@type": "Answer", "text": "A."}},
            {"@type": "Question", "name": "Q2?", "acceptedAnswer": {"@type": "Answer"}}]}
        r = sc.check_html("t", page(json.dumps(data)))
        self.assertEqual(r.errors, 1)
        self.assertTrue(any('"text"' in m for m in msgs(r, "error")))
        self.assertTrue(any("government and health" in m for m in msgs(r, "info")))

    def test_dotted_and_alternative_paths(self):
        data = {"@context": "https://schema.org", "@type": "SoftwareApplication", "name": "App",
                "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD", "availability": "https://schema.org/InStock"},
                "aggregateRating": {"@type": "AggregateRating", "ratingValue": "4.6", "reviewCount": "12"},
                "applicationCategory": "DeveloperApplication", "operatingSystem": "Web"}
        r = sc.check_html("t", page(json.dumps(data)))
        self.assertEqual(r.errors, 0, msgs(r))

    def test_microdata_validated(self):
        html = '<div itemscope itemtype="https://schema.org/Event"><span itemprop="name">Expo</span></div>'
        r = sc.check_html("t", html)
        self.assertEqual(r.formats["microdata"], 1)
        errs = msgs(r, "error")
        self.assertTrue(any('"startDate"' in m for m in errs))
        self.assertTrue(any('"location"' in m for m in errs))

    def test_nested_references_not_judged_as_rich_results(self):
        data = {"@context": "https://schema.org", "@type": "Person", "name": "Baqar",
                "worksFor": {"@type": "Organization", "name": "Acxiom"},
                "subjectOf": {"@type": "NewsArticle", "headline": "Interview"}}
        r = sc.check_html("t", page(json.dumps(data)))
        self.assertEqual(r.warnings, 0, msgs(r))
        self.assertIn("NewsArticle", r.types)

    def test_multiple_types_same_rule_reported_once(self):
        data = {"@context": "https://schema.org", "@type": ["LocalBusiness", "Dentist"], "name": "Smile"}
        r = sc.check_html("t", page(json.dumps(data)))
        self.assertEqual(sum(1 for m in msgs(r, "error") if '"address"' in m), 1)

    def test_no_markup(self):
        r = sc.check_html("t", "<html><body>Hello</body></html>")
        self.assertEqual(r.types, [])
        self.assertTrue(any("No JSON-LD or microdata" in m for m in msgs(r, "info")))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/good":
            body, code = page(GOOD_PRODUCT), 200
        elif self.path == "/sitemap.xml":
            body = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    "<url><loc>%s/good</loc></url></urlset>" % self.server.base)
            code = 200
        else:
            body, code = "not found", 404
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class NetworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.server.base = cls.base
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_check_url_and_404(self):
        ok = sc.check_url(self.base + "/good")
        self.assertEqual(ok.status, 200)
        self.assertEqual(ok.errors, 0)
        missing = sc.check_url(self.base + "/missing")
        self.assertEqual(missing.error, "HTTP 404")

    def test_sitemap_and_outputs_and_cli(self):
        urls = sc.urls_from_sitemap(self.base + "/sitemap.xml", sc.new_session())
        self.assertEqual(urls, [self.base + "/good"])
        reports = [sc.check_url(u) for u in urls]
        buf = io.StringIO()
        sc.write_csv(reports, buf)
        self.assertIn("No issues found", buf.getvalue())
        buf = io.StringIO()
        sc.write_json(reports, buf)
        self.assertEqual(json.loads(buf.getvalue())[0]["errors"], 0)
        self.assertEqual(sc.main([self.base + "/good"]), 0)
        self.assertEqual(sc.main([self.base + "/missing"]), 1)


if __name__ == "__main__":
    unittest.main()
