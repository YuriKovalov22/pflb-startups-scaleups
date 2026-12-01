"""Funded startups & scaleups for a Tommos workspace — the companies PFLB sells to.

Each record is a company (a prospect, by its domain) that has just announced a funding
round, read from public funding-news feeds. One run:

  1. reads the RSS feeds (named hosts only);
  2. keeps the items that announce a real COMPANY round — dropping VC-fund closes,
     rumours, cancelled raises and accelerator-cohort listicles (the same junk filter
     as the pond);
  3. resolves the company's own domain from the article's outbound links (the domain is
     the identity — names collide, domains do not);
  4. gives back a prospect with the round as evidence.

No key, no model. It reads only the feeds and the articles they link to; it never fetches a
company's own site, so the host list stays fixed. Enrichment that reads the company site
(the four qualification signals, the description) is deliberately NOT here — a sandbox module
cannot reach an arbitrary host, and that scoring is the workspace's job, not the finder's.
"""
import re
import time
from tommos_module import ContractError, a_date, a_domain, a_prospect, fetch, log, the_cursor

# ----------------------------------------------------------------------------- knobs
FIRST_RUN_DAYS = 10         # how far back the very first run (no cursor) looks
MAX_ARTICLES = 40           # article fetches per run
MAX_SECONDS = 120           # no new article after this: the manifest gives a run 180 s, and one article may take 30
SEEN_KEPT = 400             # article links remembered in the cursor, so old stories are not re-read

FEEDS = [
    # First: it holds its last 15 stories, about a day, so it must not wait behind the others for the cap. US software
    # rounds no other feed here has (26 of 48 the module missed on 11-29 Nov 2026), since v0.1.9.
    ("thesaasnews", "https://www.thesaasnews.com/feed"),
    ("fintech.global", "https://fintech.global/feed/"),
    ("techcrunch-venture", "https://techcrunch.com/category/venture/feed/"),
    ("techcrunch-fintech", "https://techcrunch.com/category/fintech/feed/"),
    ("techcrunch-security", "https://techcrunch.com/category/security/feed/"),
    ("eu-startups", "https://www.eu-startups.com/feed/"),   # answers 403 to ~2 runs in 3 from the cloud (15-27 Nov
                                                            # 2026); kept: its ~3-day feed outlives the misses, and
                                                            # it carries Western European rounds no other feed has
    ("therecursive", "https://www.therecursive.com/rss/"),   # Central and Eastern European rounds, since v0.1.4
    ("tech.eu", "https://tech.eu/feed/"),
    ("techfundingnews", "https://techfundingnews.com/feed/"),
]

# ----------------------------------------------------------------------------- round detection (ported)
RAISE = re.compile(r"\b(raise[sd]?|secure[sd]?|closes?|lands?|bags?|nets?|scores?)\b.{0,40}"
                   r"(\$|€|£)\s?\d|(\bseries\s+[a-f]\b)|\bfunding round\b|\bseed round\b", re.I)
FUND = re.compile(r"\b(fund\s+(i{1,3}|iv|v|\d)|venture (fund|capital)|vc fund|"
                  r"capital partners|growth fund|launches? a \$?\d+.{0,20}fund)\b", re.I)
SERIES = re.compile(r"\bseries\s+([a-f])\b", re.I)

_ROUND_PATTERNS = [
    (r"pre[\s-]?seed", "Pre-seed"),
    (r"series\s+([A-H])", None),
    (r"\bseed\b", "Seed"),
    (r"\bgrowth\b", "Growth"),
    (r"\bbridge\b", "Bridge"),
    (r"\bangel\b", "Angel"),
    (r"\bgrant\b", "Grant"),
    (r"\bdebt\b", "Debt"),
    (r"\bIPO\b", "IPO"),
]


def round_name(series, headline):
    if series:
        return "Series " + series if len(str(series)) == 1 else str(series)
    txt = headline or ""
    for pat, label in _ROUND_PATTERNS:
        m = re.search(pat, txt, re.I)
        if m:
            return label or ("Series " + m.group(1).upper())
    return None


# ----------------------------------------------------------------------------- amount (ported funding_parse)
MULT = {"k": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9,
        "t": 1e12, "tn": 1e12, "trillion": 1e12}
TO_USD = {"$": 1.0, "€": 1.08, "£": 1.27}
# "€750,000" is a grouped number and "€2,5M" a decimal comma; the unit is a whole word, so "$5 maker" has none.
AMOUNT = re.compile(r"([$€£])\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d{1,2}(?!\d))?(?:\.\d+)?)"
                    r"(?:\s*(k|million|mn|m|billion|bn|b|trillion|tn|t)\b)?", re.I)
# The ISO code behind a bare symbol. A prefixed symbol (A$, C$, S$, NZ$, HK$, R$) names another
# currency altogether, so the code is left unknown rather than guessed: the money fact is a claim.
ISO = {"$": "USD", "€": "EUR", "£": "GBP"}


def _iso(title, m):
    """The ISO code of the matched amount, or None when the symbol carries a letter before it."""
    if title[max(0, m.start() - 1):m.start()].isalnum():
        return None
    return ISO.get(m.group(1))


def _is_valuation(title, m):
    after = title[m.end():m.end() + 16].lower()
    before = title[max(0, m.start() - 24):m.start()].lower()
    return ("valuation" in after or "valued" in after or "post-money" in after
            or "valuation" in before or "worth" in before)


REVENUE_WORD = re.compile(r"\b(?:revenue|arr|sales|turnover|run[- ]rate|bookings|income)\b((?:\W+\w+){0,3}?)\W*$")
RAISED_WORD = re.compile(r"\b(?:rais|secur|clos|land|bag|net|round|series|fund|invest|back|seed)", re.I)


def _is_revenue(title, m):
    """A figure the headline names as the company's revenue, not money raised ("annualised revenue hits $700M").
    The revenue word stands at most three words before the figure, with no word of a raise between them:
    "Sales AI startup Acme raises $12M" and "Fixed income fintech Acme closes $30M" are rounds."""
    before = title[max(0, m.start() - 40):m.start()]
    before = AMOUNT.split(before)[-1].lower()   # only the words since the figure before it, if any
    after = title[m.end():m.end() + 12].lower()
    w = REVENUE_WORD.search(before)
    return bool((w and not RAISED_WORD.search(w.group(1)))
                or re.search(r"^\s*(?:in\s+)?(?:arr|revenue|of revenue|in revenue|in sales)\b", after))


def _raise_score(title, m):
    ctx = title[max(0, m.start() - 26):m.end() + 20].lower()
    return 2 if re.search(r"raise|secure|close|land|bag|net|score|round|series|funding|invest|back", ctx) else 0


def amount(title):
    ms = list(AMOUNT.finditer(title))
    if not ms:
        return None, None, None, None
    # Only money raised is the round's amount: a valuation or a revenue figure is no round, and with no other figure
    # the headline names no amount (the card then shows none rather than another figure as the round).
    cands = [m for m in ms if not _is_valuation(title, m) and not _is_revenue(title, m)]
    if not cands:
        return None, None, None, None
    cands.sort(key=lambda m: (-_raise_score(title, m), m.start()))
    m = cands[0]
    cur = m.group(1)
    n = m.group(2)
    n = n.replace(",", "") if re.search(r",\d{3}", n) else n.replace(",", ".")
    v = float(n) * MULT.get((m.group(3) or "").lower(), 1)
    return round(v), cur, round(v * TO_USD.get(cur, 1.0)), _iso(title, m)


# ----------------------------------------------------------------------------- the junk filter (ported)
FUND_CLOSE = re.compile(
    r"\bcloses?\b.{0,45}\bfund\b|"
    r"\b(debut|new|venture|growth|vc|seed|climate|impact|flagship|deeptech|defen[cs]e)\s+fund\b|"
    r"\bfund\s+(i{1,3}|iv|v|\d)\b|"
    r"\bto back\b.{0,50}\b(startups?|founders?|companies|teams|businesses|the next|"
    r"early[- ]stage|pre[- ]seed|seed[- ]stage|infrastructure)\b|"
    r"\b(raises?|lands?|closes?)\b.{0,30}\bto (back|invest)\b", re.I)
NAME_IS_FIRM = re.compile(r"\b(ventures?|venture partners|vc)\b", re.I)
RAISE_VERB = re.compile(r"\b(closes?|raises?|lands?|secures?)\b", re.I)
RUMOR = re.compile(r"\bin (?:early |advanced |final |preliminary )?talks\b|reportedly|could raise|is said to|rumou?red|"
                   r"plans to raise|in discussions", re.I)
FUND_FUNDS = re.compile(r"\b(new|fresh|additional)\s+funds\b", re.I)
CANCELLED = re.compile(r"\b(scrub(s|bed)?|scrap(s|ped)?|shelv(es|ed|ing)?|"
                       r"cancell?(s|ed|ing)?|call(s|ed)?\s+off|abandon(s|ed|ing)?|"
                       r"pull(s|ed)?\s+(its|the)\s+(round|raise|funding)|"
                       r"walk(s|ed)?\s+away)\b", re.I)
ACCELERATOR = re.compile(r"\bstartups\s+raise[sd]?\b|\bFuture\s+\d{2}\b|"
                         r"\bunveils?\b.{0,45}\bstartups\b|\bcohort\b|"
                         r"\baccelerator\b.{0,30}\b(names?|unveils?|reveals?|picks?)\b", re.I)
# The thing raising is itself a backer of other companies — a VC firm, not an operating company
# ("Helsing backer Plural raises €1B…"). "backer" is the noun (the one who backs), not "backed".
BACKER = re.compile(r"\bbacker\b.{0,24}\b(raises?|secures?|closes?|lands?|nets?|bags?)\b", re.I)
# …or the money is explicitly to invest in OTHER companies ("raises $X to fund startups / moonshots").
# Kept to clearly-VC objects (startups, companies, founders, moonshots…) so a company funding its
# OWN expansion ("to fund its growth") is not caught.
TO_INVEST = re.compile(r"\bto\s+(back|invest in|fund|deploy into|bet on)\b.{0,50}"
                       r"\b(startups?|founders?|other compan(y|ies)|portfolio|"
                       r"early[- ]stage|ventures?|moonshots?)\b", re.I)


# A listing on a stock market is no funding round: "closes at a $1.75 trillion valuation after its IPO". A round ahead of
# a listing ("pre-IPO round", "raises $50M ahead of IPO") stays.
LISTING = re.compile(r"\b(nasdaq|nyse|stock[- ]market|public[- ]market)\s+debut\b|"
                     r"\b(prices?|priced)\b.{0,25}\bIPO\b|\bIPO\s+(raises?|raised|prices?|priced)\b|"
                     r"\b(in|after|from)\s+(?:(?:its|an|a|the)\s+)?(?:[$€£]\s?[\d.,]+\s*\w*\s+)?IPO\b|"
                     r"[$€£]\s?[\d.,]+\s*(?:m|bn|b|million|billion)?\s+IPO\b", re.I)
NOT_A_COMPANY = re.compile(r"\b(task\s?force|charity|non-?profit)\b", re.I)


def exclude_reason(title, name=""):
    if FUND_CLOSE.search(title) or FUND_FUNDS.search(title) or TO_INVEST.search(title):
        return "a VC fund, not a company round"
    if BACKER.search(title):
        return "a backer of other companies (a VC), not an operating company"
    if name and NAME_IS_FIRM.search(name) and RAISE_VERB.search(title):
        return "a VC fund, not a company round"
    if CANCELLED.search(title):
        return "a cancelled or withdrawn round, not a completed one"
    if ACCELERATOR.search(title):
        return "an accelerator cohort, not one company"
    if RUMOR.search(title):
        return "a rumoured round, not an announced one"
    if LISTING.search(title):
        return "a listing on a stock market, not a funding round"
    if NOT_A_COMPANY.search(title):
        return "a task force or a charity, not a company"
    return None


# ----------------------------------------------------------------------------- the source profile (software / tech)
# The source is "funded software / tech companies". The feeds are tech-leaning, so this is a
# conservative NEGATIVE filter: it drops a round whose headline clearly belongs to a non-software
# sector (a sports league, a brewery, a fashion label, a hotel, a property developer...), and
# leaves fintech / healthtech / SaaS / deep-tech alone. It is deliberately not a positive "must be
# software" test — that would wrongly drop the many tech companies whose headline names no sector.
OFF_PROFILE = re.compile(
    r"\b(climbing|football|soccer|basketball|baseball|ice\s?hockey|rugby|cricket|tennis|golf|"
    r"motorsport|racing\s+team|athletics?|sports?\s+(league|team|club|franchise)|\bleague\b|e?sports?|"
    r"brewery|brewing|distiller(y|ies)|winery|vineyard|restaurant|cafe|coffee\s+(shop|chain|brand)|"
    r"beverage|bakery|confectioner|"
    r"apparel|fashion|footwear|sneaker|clothing|cosmetics?|skincare|makeup|perfume|jewell?ery|"
    r"hotel|resort|hospitality|"
    r"real\s?estate|property\s+(developer|development)|homebuilder|house\s?builder|"
    r"cannabis|dispensary|winemaker)\b", re.I)


def off_profile(title, name=""):
    return bool(OFF_PROFILE.search(title) or (name and OFF_PROFILE.search(name)))


# ----------------------------------------------------------------------------- name scrubbing (ported)
APOS = "'’‘´"
LEAD = [
    r"^(exclusive|breaking|update|report)\s*[:\-]\s*",
    r"^[A-Z][\w.\-]+(?:\s+[A-Z][\w.\-]+)?[" + APOS + r"]s\s+\w+\s+(?=[A-Z0-9])",
    r"^[A-Z][\w\-]+[" + APOS + r"]s\s+(?=[A-Z0-9])",
    r"^[\w\-]+-based\s+(?=[A-Z0-9])",
    r"^(the\s+)?[\w\-]+\s+(startup|scale-?up|company|firm|spin-?out|unicorn|vendor|platform|"
    r"maker|developer|provider|giant)\s+(?=[A-Z0-9])",
    r"^[A-Z]{2,}\s+[A-Z][\w\-]+\s+spin-?out\s+(?=[A-Z0-9])",
    r"^(ai|agtech|fintech|healthtech|insurtech|proptech|climatetech|deeptech|cybersecurity|"
    r"security|defence|defense|biotech|edtech|foodtech|legaltech|regtech)\s+(?=[A-Z0-9])",
    r"^(dutch|german|french|british|italian|spanish|swedish|danish|finnish|norwegian|swiss|"
    r"polish|indian|israeli|us|uk)\s+(?=[A-Z0-9])",
]
TRAIL = r"\s+(reportedly|exclusively|said to|apparently|officially|finally|just|now)$"
NAME_TAIL = re.compile(r"\s+(hits?|jumps?|leaps?|soars?|reaches?|doubles?|tops?|"
                       r"eyes?|opens?)\b.*$", re.I)
NAME_LEAD = [
    (re.compile(r"^unicorn alert:\s*", re.I), ""),
    (re.compile(r"^[\w.\-]+(?:\s+and\s+[\w.\-]+)?\s+backer\s+", re.I), ""),
    (re.compile(r"^[\w.&\-]+(?:\s+[\w.&\-]+)?\s+leads?\s+", re.I), ""),
    (re.compile(r"^[\w.\-]+-backed\s+", re.I), ""),
]
POSS_FOUNDER = re.compile(r"^.*?[" + APOS + r"]s\s+(?=[A-Z])")
POSS_TAIL = re.compile(r"[" + APOS + r"]s\s+[a-z$€£\d].*$")
DESC_LEAD = {"ai", "british", "french", "german", "dutch", "spanish", "italian",
             "european", "us", "uk", "u.s.", "american", "israeli", "indian",
             "chinese", "korean", "japanese", "african", "swedish", "finnish",
             "norwegian", "swiss", "canadian", "australian", "singaporean",
             "austrian", "belgian", "irish", "polish", "portuguese", "danish",
             "czech", "estonian", "latvian", "brazilian", "mexican", "emirati",
             "saudi", "turkish", "greek", "ukrainian", "romanian", "nigerian",
             "neocloud", "fintech", "insurtech", "healthtech", "biotech",
             "deeptech", "proptech", "edtech", "adtech", "legaltech", "agritech",
             "foodtech", "cleantech", "medtech", "regtech", "martech", "hrtech",
             "startup", "spin-out", "spinout", "maker", "firm", "group", "based",
             "backed", "crypto", "robotics", "quantum", "drone", "space", "gaming"}
CLAUSE_LEAD = re.compile(r"^[^,]{1,55},\s+(?=[A-Z0-9])")


def company(title):
    """The subject of the sentence, up to the verb, with descriptive wrapping stripped."""
    t = re.split(r"\b(raise[sd]?|secure[sd]?|closes?|lands?|bags?|nets?|scores?|announces?)\b",
                 title, maxsplit=1, flags=re.I)[0]
    t = t.strip(" ,:-–—")
    for _ in range(4):
        before = t
        for pat in LEAD:
            t = re.sub(pat, "", t, count=1, flags=re.I)
        t = re.sub(TRAIL, "", t, flags=re.I)
        if t == before:
            break
    return t.strip(" ,:-–—").strip()


def scrub_name(name):
    n = CLAUSE_LEAD.sub("", name, count=1)
    toks = n.split()
    i = 0
    while i < len(toks) - 1 and toks[i].lower().strip(".,&") in DESC_LEAD:
        i += 1
    if i:
        n = " ".join(toks[i:])
    for rx, rep in NAME_LEAD:
        n = rx.sub(rep, n, count=1)
    n = POSS_FOUNDER.sub("", n, count=1)
    n = NAME_TAIL.sub("", n)
    n = POSS_TAIL.sub("", n)
    n = re.sub(r"\s+(has|to|as|is|and|in|the|a|after|with|that|for)$", "", n, flags=re.I)
    n = n.strip(" ,:-–—")
    return n or name


# ----------------------------------------------------------------------------- RSS + domain resolver (ported)
import html as _html


def items(xml):
    for block in re.findall(r"<item[^>]*>(.*?)</item>", xml, re.S):
        def tag(t):
            m = re.search(rf"<{t}[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{t}>", block, re.S)
            return _html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""
        yield {"title": tag("title"), "link": tag("link"), "date": tag("pubDate")}


NEVER = {
    "techcrunch.com", "eu-startups.com", "therecursive.com", "fintech.global", "finsmes.com", "geekwire.com",
    "tech.eu", "techfundingnews.com", "thesaasnews.com",
    "twitter.com", "x.com", "linkedin.com", "facebook.com", "instagram.com", "youtube.com",
    "crunchbase.com", "wikipedia.org", "apple.com", "google.com", "play.google.com",
    "wordpress.org", "gravatar.com", "feedburner.com", "prnewswire.com", "businesswire.com",
    "medium.com", "substack.com", "github.com", "reddit.com", "bsky.app", "threads.net",
    "yahoo.com", "bloomberg.com", "reuters.com", "forbes.com", "wsj.com", "ft.com",
}
STRIP = re.compile(r"[^a-z0-9]")


def _host(url):
    from urllib.parse import urlparse
    try:
        h = urlparse(url).netloc.lower()
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def registrable(h):
    parts = h.split(".")
    return ".".join(parts[-2:]) if len(parts) > 2 and len(parts[-2]) > 3 else h


def candidates(html_text, article_host):
    import collections
    out = collections.Counter()
    for m in re.finditer(r"href=[\"'](https?://[^\"'#?]+)", html_text, re.I):
        h = _host(m.group(1))
        if not h or h == article_host:
            continue
        base = registrable(h)
        if base in NEVER or any(base.endswith("." + n) for n in NEVER):
            continue
        if base.endswith(".gov") or base.endswith(".edu"):
            continue
        out[base] += 1
    return out


# The headline rarely IS the company's name: the subject can be the backer ("CapitalG back
# Fractile …"), a descriptor can wrap it ("defencetech UFORCE …", "German startup Daisytuner …"),
# or the name sits deep in the sentence ("$500M funding round in Agile Robots"). Scrubbing the
# headline down to a name is lossy, and a wrong name becomes a card title, a letter's greeting and
# a page title. So the name and the domain are resolved TOGETHER: the one outbound domain whose
# own stem matches a run of words in the headline gives both — the domain is the identity, and
# those same words are the company's real name. No confident match → no record (better than a
# headline). This also recovers rounds the old name-first scrub lost ("domain unresolved").
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9.&'’\-]*")
_NAME_STOP = {
    "the", "a", "an", "and", "of", "to", "in", "for", "with", "at", "on", "by", "from", "its",
    "has", "have", "after", "amid", "as", "is", "it", "that", "this", "new",
    "raise", "raises", "raised", "raising", "secure", "secures", "secured", "close", "closes",
    "closed", "land", "lands", "landed", "bag", "bags", "net", "nets", "score", "scores",
    "announce", "announces", "announced", "back", "backs", "backed", "backer", "lead", "leads",
    "led", "invest", "invests", "funding", "fund", "round", "series", "seed", "pre", "valuation",
    "valued", "worth", "startup", "scaleup", "scale-up", "company", "firm", "maker", "million",
    "billion", "bn", "launches", "launch",
}


def _name_windows(title):
    """Runs of up to 4 adjacent name-like words in the headline, longest first per start, each as
    (text, squashed-lowercase). A name-like word starts with a capital or digit (or is all-caps)
    and is not a funding/stopword — so 'Agile Robots', 'UFORCE', 'Blue J' qualify, 'raises' does not."""
    toks = _WORD.findall(title)

    def namey(w):
        return bool(w) and (w[0].isupper() or w[0].isdigit() or w.isupper()) and w.lower().strip(".") not in _NAME_STOP

    n = len(toks)
    for i in range(n):
        if not namey(toks[i]):
            continue
        run = []
        for j in range(i, min(i + 4, n)):
            if not namey(toks[j]):
                break
            run.append(toks[j])
        for k in range(len(run), 0, -1):
            text = " ".join(run[:k])
            sq = STRIP.sub("", text.lower())
            if sq:
                yield text, sq


def _stem_quality(stem_sq, sq):
    if sq == stem_sq:
        return 100
    if len(sq) >= 4 and (stem_sq.startswith(sq) or sq.startswith(stem_sq)):
        return 85
    if len(sq) >= 5 and (sq in stem_sq or stem_sq in sq):
        return 65
    return 0


def _clean_name(text):
    n = re.sub(r"\s+", " ", text).strip(" ,:;–—-" + APOS + '"“”')
    n = POSS_TAIL.sub("", n).strip()
    return n


def resolve(title, cands):
    """Return (domain, name, why). The domain is the outbound link whose stem best matches a name in
    the headline; the name is those matched words. None when nothing matches with confidence."""
    windows = list(_name_windows(title))
    best = None  # (quality, outbound_count, -len(dom), dom, name)
    for dom, cnt in cands.items():
        stem_sq = STRIP.sub("", dom.rsplit(".", 1)[0])
        if len(stem_sq) < 3:
            continue
        local = None  # (quality, len(sq), name)
        for text, sq in windows:
            q = _stem_quality(stem_sq, sq)
            if q and (local is None or q > local[0] or (q == local[0] and len(sq) < local[1])):
                local = (q, len(sq), text)
        if local:
            cand = (local[0], cnt, -len(dom), dom, local[2])
            if best is None or cand > best:
                best = cand
    if best is None:
        return None, None, f"no outbound domain matches a name in the headline (of {len(cands)})"
    q, cnt, _neg, dom, name = best
    if q < 65:
        return None, None, "only a weak name/domain match"
    name = _clean_name(name)
    if not (2 <= len(name) <= 70):
        return None, None, "the matched name did not clean up"
    return dom, name, f"{dom} matches «{name}» in the headline (q{q})"


# ----------------------------------------------------------------------------- mapping + find
def _money(native, cur):
    if not native:
        return ""
    if native >= 1e9:
        s = f"{native / 1e9:.1f}".rstrip("0").rstrip(".") + "B"
    elif native >= 1e6:
        s = f"{native / 1e6:.0f}M"
    elif native >= 1e3:
        s = f"{native / 1e3:.0f}K"
    else:
        s = str(native)
    return f"{cur}{s}"


def _matched(name, rnd, money, feed_name):
    bits = ["a funded software / tech company"]
    if rnd and money:
        bits.append(f"{rnd} round, {money}")
    elif rnd:
        bits.append(f"{rnd} round")
    elif money:
        bits.append(f"round of {money}")
    bits.append(f"announced via {feed_name}")
    rule = " — ".join([bits[0], ", ".join(bits[1:])]) if len(bits) > 1 else bits[0]
    return rule[:300]


def _day(pubdate):
    return a_date(pubdate)


def _days_before(iso, days):
    from datetime import datetime, timedelta, timezone
    d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    d = (d if d.tzinfo else d.replace(tzinfo=timezone.utc)) - timedelta(days=days)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def find(context):
    now = context["now"]
    floor = a_date(_days_before(now, FIRST_RUN_DAYS))
    cursor = the_cursor(context, {"seen": []}) or {}
    seen = set(cursor.get("seen") or [])
    by_domain, newseen, fetched = {}, [], 0
    stop, began = False, time.monotonic()

    for feed_name, url in FEEDS:
        if stop:
            break
        try:
            answer = fetch(url, tries=2, timeout_s=15)
        except Exception as e:
            log.warning(f"{feed_name}: feed unreachable ({e})")
            continue
        if not answer.ok:
            log.warning(f"{feed_name}: feed answered {answer.status}")
            continue
        its = list(items(answer.text()))
        log.read(f"{feed_name}", len(its))
        for it in its:
            title, link = it["title"], it["link"]
            if not link or link in seen:
                continue
            # One bad item never aborts the run — a daily source must keep collecting the rest.
            try:
                when = _day(it["date"]) or a_date(now)
                if when < floor:
                    continue
                if not RAISE.search(title):
                    continue
                if FUND.search(title):
                    log.skipped(link, "a fund raising capital, not an operating company")
                    newseen.append(link)
                    continue
                rough = scrub_name(company(title))      # a rough subject, only for the cheap pre-fetch gates
                if not (2 <= len(rough) <= 90):
                    log.skipped(link, "no company in the headline")
                    newseen.append(link)
                    continue
                reason = exclude_reason(title, rough)
                if reason:
                    log.skipped(link, reason)
                    newseen.append(link)
                    continue
                if off_profile(title, rough):
                    log.skipped(link, "a non-software sector, outside this source's profile")
                    newseen.append(link)
                    continue
                if fetched >= MAX_ARTICLES or time.monotonic() - began > MAX_SECONDS:
                    log.warning("hit the per-run article cap or the run's time; the rest wait for the next run")
                    stop = True
                    break
                try:
                    art = fetch(link, tries=2, timeout_s=15)
                except Exception as e:
                    log.skipped(link, f"article unreachable ({e})")
                    continue
                fetched += 1
                if not art.ok:
                    log.skipped(link, f"the article answered {art.status}")
                    newseen.append(link)
                    continue
                dom, name, why = resolve(title, candidates(art.text(), _host(link)))
                newseen.append(link)
                if not dom:
                    log.skipped(link, f"domain unresolved: {why}")
                    continue
                if off_profile(title, name):          # the resolved name may name a sector the headline did not
                    log.skipped(link, "a non-software sector, outside this source's profile")
                    continue
                native, cur, _usd, iso = amount(title)
                rnd = round_name(SERIES.search(title).group(1).upper() if SERIES.search(title) else None, title)
                # An amount is named only where its currency is certain: "A$1.26m" is not dollars,
                # so the sum is left to the headline in the quote rather than stated as a figure.
                money = _money(native, cur) if (native and iso) else None
                ev = {
                    "what": ("Announced " + ((rnd + " ") if rnd else "") + "funding"
                             + ((" (" + money + ")") if money else "")),
                    "url": link,
                    "date": when,
                    "quote": title[:1000],
                }
                # The facts the manifest names, so a card shows the round and the amount without
                # reading the evidence. A fact nobody could read from the headline is left out.
                facts = {"source": feed_name}
                if rnd:
                    facts["round"] = rnd
                if money:
                    facts["amount"] = {"amount": native, "currency": iso}
                if when:
                    facts["announced"] = when
                if dom in by_domain:
                    by_domain[dom]["evidence"].append(ev)
                    for k, v in facts.items():      # a second article fills only what the first did not know
                        by_domain[dom]["facts"].setdefault(k, v)
                else:
                    by_domain[dom] = dict(
                        domain=dom, name=name, matched=_matched(name, rnd, money, feed_name),
                        evidence=[ev], segment="Startups & scaleups", facts=facts,
                    )   # no score: the module gives no estimate of a company; the round is a fact of the evidence
            except Exception as e:
                log.skipped(link, f"could not be read ({type(e).__name__})")
                newseen.append(link)
                continue

    records = []
    for fields in by_domain.values():
        try:
            records.append(a_prospect(**fields))
        except ContractError as e:
            records.append(e.record)
    kept = (newseen + [s for s in seen if s not in set(newseen)])[:SEEN_KEPT]
    return {"records": records, "cursor": {"seen": kept}}
