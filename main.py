
import re
import time
import logging
import requests
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, urlunparse, parse_qs, urlencode
from email.utils import parsedate_to_datetime, format_datetime
from datetime import datetime, timezone
from html import unescape


# ============================================================
# 日经中文网：官方 RSS 摘要增强版
# ============================================================

FEED_FILE = "feed.xml"

# 优先繁体官方 RSS，失败时尝试简体官方 RSS
RSS_URLS = [
    "https://zh.cn.nikkei.com/rss.html",
    "http://zh.cn.nikkei.com/rss.html",
    "https://cn.nikkei.com/rss.html",
    "http://cn.nikkei.com/rss.html",
]

MAX_ITEMS = 30
REQUEST_DELAY = 1.2
RETRY_TIMES = 3

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "application/rss+xml, application/xml, text/xml, "
        "text/html;q=0.9, */*;q=0.8"
    ),
    "Accept-Language": "zh-TW,zh-CN;q=0.9,en-US;q=0.8",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

session = requests.Session()
session.headers.update(HEADERS)


# ============================================================
# 基础工具
# ============================================================

def clean_text(value):
    if not value:
        return ""

    value = unescape(str(value))

    value = BeautifulSoup(
        value,
        "html.parser"
    ).get_text(" ", strip=True)

    value = re.sub(r"\s+", " ", value)

    return value.strip()


def local_name(tag):
    return tag.tag.split("}")[-1].lower()


def child_text(parent, names):
    names = [name.lower() for name in names]

    for child in list(parent):
        if local_name(child) in names:
            return "".join(child.itertext()).strip()

    return ""


def parse_date(value):
    if not value:
        return datetime.now(timezone.utc)

    try:
        dt = parsedate_to_datetime(value)

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return dt.astimezone(timezone.utc)

    except Exception:
        pass

    try:
        dt = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return dt.astimezone(timezone.utc)

    except Exception:
        return datetime.now(timezone.utc)


def usable_summary(summary, title=""):
    summary = clean_text(summary)

    if len(summary) < 25:
        return False

    if summary == clean_text(title):
        return False

    if summary.replace(" ", "") == clean_text(title).replace(" ", ""):
        return False

    return True


# ============================================================
# HTTP 请求
# ============================================================

def request_url(url, purpose="网页"):
    for attempt in range(1, RETRY_TIMES + 1):

        try:
            response = session.get(
                url,
                timeout=30,
                allow_redirects=True
            )

            logging.info(
                "%s请求 | HTTP %s | %s 字节 | %s",
                purpose,
                response.status_code,
                len(response.content),
                response.url
            )

            if response.status_code != 200:
                logging.warning(
                    "%s请求未成功：HTTP %s",
                    purpose,
                    response.status_code
                )
                continue

            if len(response.content) < 50:
                logging.warning("%s响应内容过短", purpose)
                continue

            return response

        except requests.RequestException as e:
            logging.warning(
                "%s请求异常（%s/%s）：%s",
                purpose,
                attempt,
                RETRY_TIMES,
                e
            )

        if attempt < RETRY_TIMES:
            time.sleep(2 * attempt)

    return None


# ============================================================
# 读取官方 RSS
# ============================================================

def parse_official_rss(content):
    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        logging.warning("RSS XML 解析失败：%s", e)
        return []

    items = []

    for node in root.iter():
        if local_name(node) != "item":
            continue

        title = clean_text(
            child_text(node, ["title"])
        )

        link = clean_text(
            child_text(node, ["link"])
        )

        description = clean_text(
            child_text(node, ["description", "summary"])
        )

        pub_date = child_text(
            node,
            ["pubDate", "published", "updated", "date"]
        )

        if not title or not link:
            continue

        link = urljoin(
            "https://zh.cn.nikkei.com/",
            link
        )

        parsed = urlparse(link)

        if parsed.scheme not in ("http", "https"):
            continue

        if not parsed.netloc.endswith("nikkei.com"):
            continue

        items.append({
            "title": title,
            "link": link,
            "rss_summary": description,
            "published": parse_date(pub_date),
        })

    return items


def fetch_official_rss():
    for rss_url in RSS_URLS:

        logging.info("=" * 60)
        logging.info("尝试官方 RSS：%s", rss_url)

        response = request_url(
            rss_url,
            "官方 RSS"
        )

        if response is None:
            continue

        items = parse_official_rss(
            response.content
        )

        if not items:
            logging.warning(
                "该地址没有解析到有效 RSS 条目"
            )
            continue

        logging.info(
            "官方 RSS 获取成功：%s 篇",
            len(items)
        )

        for item in items[:5]:
            logging.info(
                "RSS 条目：%s",
                item["title"]
            )

        return items[:MAX_ITEMS], rss_url

    raise RuntimeError(
        "所有日经中文网官方 RSS 地址均无法取得有效新闻"
    )


# ============================================================
# 文章网页摘要提取
# ============================================================

def extract_native_summary(soup):
    """
    优先读取文章网页自己的摘要或导语。
    """

    meta_selectors = [
        ("property", "og:description"),
        ("name", "description"),
        ("name", "twitter:description"),
    ]

    for attr, value in meta_selectors:

        node = soup.find(
            "meta",
            attrs={attr: value}
        )

        if node:
            summary = clean_text(
                node.get("content", "")
            )

            if usable_summary(summary):
                return summary

    intro_selectors = [
        ".introtext",
        ".article-intro",
        ".article__intro",
        ".article-introtext",
        ".itemIntroText",
        ".lead",
        ".article-lead",
        ".item-page .introtext",
    ]

    for selector in intro_selectors:

        node = soup.select_one(selector)

        if node:
            summary = clean_text(
                node.get_text(" ", strip=True)
            )

            if usable_summary(summary):
                return summary

    return ""


# ============================================================
# 文章正文提取
# ============================================================

def extract_article_body(soup):
    """
    日经中文网文章正文优先尝试 #contentDiv。
    """

    selectors = [
        "#contentDiv",
        ".item-page",
        ".article-content",
        ".articleBody",
        ".article-body",
        ".itemFullText",
        "article",
        "main",
    ]

    container = None

    for selector in selectors:

        node = soup.select_one(selector)

        if node:
            text = clean_text(
                node.get_text(" ", strip=True)
            )

            if len(text) > 150:
                container = node
                break

    if container is None:
        container = soup.body or soup

    for node in container.select(
        "script, style, nav, header, footer, aside, "
        ".related, .recommend, .share, .breadcrumb, "
        ".pagination, .tags, .article-info, "
        ".social, .advertisement"
    ):
        node.decompose()

    paragraphs = []
    seen = set()

    for node in container.find_all("p"):

        text = clean_text(
            node.get_text(" ", strip=True)
        )

        if len(text) < 30:
            continue

        if text in seen:
            continue

        seen.add(text)

        excluded_words = [
            "请登录",
            "免費註冊",
            "免费注册",
            "欢迎注册日经中文网",
            "歡迎註冊日經中文網",
            "版权所有",
            "RSS订阅",
        ]

        if any(word in text for word in excluded_words):
            continue

        paragraphs.append(text)

    return paragraphs


def make_fallback_summary(paragraphs):
    """
    没有原生摘要时，根据正文多个段落概括主要内容。
    """

    if not paragraphs:
        return ""

    selected = []
    total = 0

    for paragraph in paragraphs:

        paragraph = clean_text(paragraph)

        if len(paragraph) < 30:
            continue

        selected.append(paragraph)
        total += len(paragraph)

        if total >= 550:
            break

    summary = " ".join(selected)

    if len(summary) > 700:
        summary = summary[:700]

        last_stop = max(
            summary.rfind("。"),
            summary.rfind("！"),
            summary.rfind("？"),
        )

        if last_stop >= 150:
            summary = summary[:last_stop + 1]

    return summary


# ============================================================
# 单篇文章处理
# ============================================================

def make_print_url(url):
    parsed = urlparse(url)

    params = parse_qs(parsed.query)
    params["print"] = ["1"]

    return urlunparse((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        parsed.params,
        urlencode(params, doseq=True),
        ""
    ))


def fetch_article_page(url):
    """
    优先访问日经文章打印版，再尝试普通文章页。
    """

    candidates = [
        make_print_url(url),
        url,
    ]

    tried = set()

    for candidate in candidates:

        if candidate in tried:
            continue

        tried.add(candidate)

        response = request_url(
            candidate,
            "文章页面"
        )

        if response is None:
            continue

        response.encoding = (
            response.apparent_encoding or "utf-8"
        )

        soup = BeautifulSoup(
            response.text,
            "html.parser"
        )

        text = clean_text(
            soup.get_text(" ", strip=True)
        )

        if len(text) < 100:
            continue

        return soup

    return None


def build_item(item, index, total):
    title = item["title"]
    link = item["link"]

    logging.info("-" * 60)
    logging.info(
        "处理第 %s/%s 篇：%s",
        index,
        total,
        title
    )

    summary = ""
    soup = fetch_article_page(link)

    if soup:

        # 第一优先级：文章网页原生摘要
        summary = extract_native_summary(soup)

        if summary:
            logging.info("摘要来源：文章网页原生摘要")

        # 第二优先级：官方 RSS 自带导语
        if not summary and usable_summary(
            item.get("rss_summary", ""),
            title
        ):
            summary = clean_text(
                item["rss_summary"]
            )
            logging.info("摘要来源：官方 RSS 原生导语")

        # 第三优先级：正文多个段落概括
        if not summary:

            logging.info(
                "网页没有可用摘要，尝试从正文概括"
            )

            paragraphs = extract_article_body(soup)

            summary = make_fallback_summary(
                paragraphs
            )

            if summary:
                logging.info(
                    "摘要来源：正文多个段落概括"
                )

    else:
        logging.warning(
            "文章网页无法访问，使用官方 RSS 导语"
        )

        if usable_summary(
            item.get("rss_summary", ""),
            title
        ):
            summary = clean_text(
                item["rss_summary"]
            )

    if not summary:
        summary = title
        logging.warning(
            "未能取得摘要，暂时使用新闻标题"
        )

    return {
        "title": title,
        "link": link,
        "description": summary,
        "published": item["published"],
    }


# ============================================================
# RSS 输出
# ============================================================

def add_text(parent, tag, value):
    node = ET.SubElement(parent, tag)
    node.text = str(value)
    return node


def write_rss(items, source_url):
    rss = ET.Element(
        "rss",
        {
            "version": "2.0",
            "{http://www.w3.org/XML/1998/namespace}lang": "zh-TW",
        }
    )

    channel = ET.SubElement(rss, "channel")

    add_text(
        channel,
        "title",
        "日经中文网 - 官方 RSS 摘要增强版"
    )

    add_text(
        channel,
        "link",
        "https://zh.cn.nikkei.com/"
    )

    add_text(
        channel,
        "description",
        "基于日经中文网官方 RSS，补充新闻文章摘要"
    )

    add_text(channel, "language", "zh-TW")

    add_text(
        channel,
        "generator",
        "GitHub Actions Nikkei RSS"
    )

    add_text(
        channel,
        "lastBuildDate",
        format_datetime(datetime.now(timezone.utc))
    )

    for item in items:

        node = ET.SubElement(channel, "item")

        add_text(node, "title", item["title"])
        add_text(node, "link", item["link"])
        add_text(node, "guid", item["link"])
        add_text(node, "description", item["description"])

        add_text(
            node,
            "pubDate",
            format_datetime(item["published"])
        )

    tree = ET.ElementTree(rss)

    ET.indent(
        tree,
        space="  ",
        level=0
    )

    tree.write(
        FEED_FILE,
        encoding="utf-8",
        xml_declaration=True
    )

    logging.info("=" * 60)
    logging.info("RSS 文件生成成功：%s", FEED_FILE)
    logging.info("最终新闻数量：%s", len(items))
    logging.info("官方来源：%s", source_url)
    logging.info("=" * 60)


# ============================================================
# 主程序
# ============================================================

def main():

    logging.info("=" * 65)
    logging.info("日经中文网官方 RSS 摘要增强程序")
    logging.info("读取官方 RSS，不再抓取栏目列表")
    logging.info("=" * 65)

    # 第一步：读取官方 RSS
    source_items, source_url = fetch_official_rss()

    if not source_items:
        raise RuntimeError(
            "官方 RSS 没有新闻条目，不生成空 RSS"
        )

    logging.info(
        "官方 RSS 共取得 %s 篇新闻",
        len(source_items)
    )

    # 第二步：逐篇补充摘要
    final_items = []

    for index, item in enumerate(source_items, 1):

        try:
            result = build_item(
                item,
                index,
                len(source_items)
            )

            final_items.append(result)

        except Exception:
            logging.exception(
                "文章处理失败：%s",
                item["title"]
            )

            # 单篇处理失败时仍保留 RSS 原始信息
            description = item.get("rss_summary", "")

            if not usable_summary(description, item["title"]):
                description = item["title"]

            final_items.append({
                "title": item["title"],
                "link": item["link"],
                "description": clean_text(description),
                "published": item["published"],
            })

        time.sleep(REQUEST_DELAY)

    if not final_items:
        raise RuntimeError(
            "没有生成有效新闻，不覆盖原有 RSS"
        )

    # 第三步：输出自己的 RSS
    write_rss(
        final_items,
        source_url
    )

    logging.info("日经中文网 RSS 摘要增强完成")


if __name__ == "__main__":
    main()
