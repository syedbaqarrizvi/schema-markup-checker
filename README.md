# Schema Markup Checker

**A free Python script that finds the structured data on your pages (JSON-LD and microdata), checks it against the properties Google documents for each rich result, and lists exactly what is missing or broken.**

Use it to audit schema across a whole site, catch broken JSON-LD after a release, or check that product, article, event and local business pages are eligible for rich results.

**Try it in your browser first:** [Schema Markup Checker on baqarrizvi.net](https://baqarrizvi.net/tools/schema-markup-checker/)

```
$ python schema_checker.py https://example.com/product/lamp
https://example.com/product/lamp
  found: Offer, Product  (2 JSON-LD, 0 microdata)
  [error] JSON-LD: JSON-LD block 2 is not valid JSON: Expecting property name enclosed in double quotes (line 4, column 3)
  [warning] Product (Product): Missing recommended property "image"
  [warning] Offer (Product > offers > Offer): Missing recommended property "availability"
  1 errors, 2 warnings
```

## Why structured data matters for SEO and AI search

- **Rich results.** Product prices, review stars, event dates, breadcrumbs and video thumbnails in Google all come from structured data, and missing one required property is enough to lose them.
- **Clear meaning for machines.** Schema tells search engines and AI systems what a page is about: who wrote it, what a product costs, where a business is. That clarity helps when AI answers decide what to cite.
- **Silent failures.** A stray comma breaks a whole JSON-LD block, and nothing on the page looks wrong. This script catches it.

## What it checks

| Check | Level |
|---|---|
| JSON-LD that is not valid JSON | error |
| Missing `@context` | error |
| Missing properties Google lists as **required** for a rich result | error |
| Missing properties Google lists as **recommended** | warning |
| Items with no `@type` | warning |
| Dates that are not ISO 8601 (e.g. `19/12/2026`) | warning |
| Relative URLs in `url`, `image`, `logo` and similar fields | warning |
| Empty values | warning |
| Rich result types Google has limited or retired (FAQ, How-to) | info |

Types covered: Article (and NewsArticle, BlogPosting), Product, Offer, BreadcrumbList, FAQPage, Event, Recipe, JobPosting, LocalBusiness (and common subtypes), Organization, VideoObject, Review, AggregateRating, SoftwareApplication, HowTo, Person and WebSite. Rules live in [`rules.json`](rules.json), so you can update them without touching the code.

Required and recommended properties are checked on the page's main items and their parts (offers, ratings, reviews, breadcrumb items, FAQ questions). A nested reference, such as an author's employer, is not judged as a separate rich result.

## Install

Python 3.10 or newer.

```bash
git clone https://github.com/syedbaqarrizvi/schema-markup-checker.git
cd schema-markup-checker
pip install -r requirements.txt
```

## Usage

```bash
# One or more pages
python schema_checker.py https://example.com/ https://example.com/product/lamp

# Every page in a sitemap, saved as CSV (one row per finding)
python schema_checker.py --sitemap https://example.com/sitemap.xml -o schema-report.csv

# A local HTML file, e.g. a template before it goes live
python schema_checker.py --file build/product.html

# Only show errors in the console
python schema_checker.py --input urls.txt --errors-only
```

| Option | Default | Description |
|---|---|---|
| `-i`, `--input` | | Text file with one URL per line |
| `-s`, `--sitemap` | | Sitemap or sitemap index URL |
| `-f`, `--file` | | Local HTML file (repeat for several) |
| `-o`, `--output` | console | Save to `.csv` or `.json` |
| `--errors-only` | off | Hide warnings in the console |
| `--workers` | 6 | Pages fetched in parallel |
| `--timeout` | 15 | Seconds per request |

The script exits with code `1` when any page has an error, so you can run it in CI before a deploy.

## Limits

- It reads the HTML your server sends. Markup added later by JavaScript (for example by a tag manager) is not seen; use Google's [Rich Results Test](https://search.google.com/test/rich-results) for those pages.
- RDFa is not parsed.
- Passing these checks makes a page **eligible** for rich results; Google still decides whether to show them.

## Run the tests

```bash
python -m unittest -v
```

## Need help with structured data?

I'm Baqar Rizvi, a Senior SEO & GEO Manager in Dubai. I help brands set up schema that wins rich results and makes them easier for AI search to understand and cite. See my [GEO services](https://baqarrizvi.net/geo-manager-dubai/) or the rest of [my free SEO tools](https://baqarrizvi.net/tools/).

## Licence

MIT. See [LICENSE](LICENSE).
