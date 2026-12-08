
import re
import time
import logging
import requests
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse
from email.utils import format_datetime
from datetime import datetime, timezone
from html import unescape


# ============================================================
# 日经中文网：中国栏目 RSS
# 新方案：直接栏目入口 + AWS 备用入口
# ============================================================

CANONICAL_URL = "https://zh.cn.nikkei.com"

SOURCES = [
    {
        "name": "AWS备用入口",
        "base": "https://elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com",
        "canonical": "https://zh.cn.nikkei.com",
    },
    {
        "name": "繁体中文",
        "base": "https://zh.cn.nikkei.com",
        "canonical": "https://zh.cn.nikkei.com",
    },
    {
        "name": "简体中文",
        "base": "https://cn.nikkei.com",
        "canonical": "https://cn.nikkei.com",
    },
]

CATEGORY_PATH = "/china.html"
FEED_FILE = "feed.xml"

MAX_ITEMS = 30
MAX_PAGES = 3
RETRY_TIMES = 2
REQUEST_DELAY = 1.5

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,"
        "application/xml;q=0.9,*/*;q=0.8"
    ),
    "Accept-Language": "zh-TW,zh-CN;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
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
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value)

    return value.strip()


def request_page(url, extra_headers=None):
    headers = extra_headers or {}

    for attempt in range(1, RETRY_TIMES + 1):
        try:
            response = session.get(
                url,
                headers=headers,
                timeout=30,
                allow_redirects=True
            )

            logging.info(
                "HTTP %s | %s | %s 字节",
                response.status_code,
                url,
                len(response.content)
            )

            if response.status_code != 200:
                time.sleep(2 * attempt)
                continue

            response.encoding = (
                response.apparent_encoding or "utf-8"
            )

            soup = BeautifulSoup(
                response.text,
                "html.parser"
            )

            page_text = clean_text(
                soup.get_text(" ", strip=True)
            )

            title = (
                soup.title.get_text(" ", strip=True)
                if soup.title else ""
            )

            logging.info("页面标题：%s", title)

            if len(page_text) < 100:
                logging.warning("页面内容过短")
                continue

            blocked = [
                "access denied",
                "request blocked",
                "verify you are human",
                "captcha",
                "robot check",
            ]

            if any(
                word in (title + page_text[:1500]).lower()
                for word in blocked
            ):
                logging.warning("检测到拦截页面")
                continue

            return soup

        except requests.RequestException as e:
            logging.warning("请求异常：%s", e)

        time.sleep(2 * attempt)

    return None


def valid_article(url):
    parsed = urlparse(url)

    if parsed.hostname not in (
        "zh.cn.nikkei.com",
        "cn.nikkei.com",
        "elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com",
    ):
        return False

    path = parsed.path.lower()

    if not path.startswith("/china/"):
        return False

    if not path.endswith(".html"):
        return False

    filename = path.split("/")[-1]

    return bool(re.search(r"\d{4,}", filename))


# ============================================================
# 日期处理
# ============================================================

def extract_date(value):
    if not value:
        return None

    patterns = [
        r"(20\d{2})-(\d{1,2})-(\d{1,2})",
        r"(20\d{2})/(\d{1,2})/(\d{1,2})",
        r"(20\d{2})(\d{2})(\d{2})",
    ]

    for pattern in patterns:
        match = re.search(pattern, value)

        if not match:
            continue

        try:
            y, m, d = map(int, match.groups())

            return datetime(
                y, m, d,
                tzinfo=timezone.utc
            )
        except ValueError:
            pass

    return None


def date_from_url(url):
    match = re.search(
        r"/\d+-(20\d{2}-\d{2}-\d{2})",
        url
    )

    if match:
        return extract_date(match.group(1))

    return None


# ============================================================
# 解析新闻栏目
# ============================================================

def extract_items(soup, source):
    results = []
    seen = set()

    anchors = soup.select("dt a[href]")

    logging.info(
        "dt a 新闻链接数量：%s",
        len(anchors)
    )

    if not anchors:
        logging.warning("没有找到 dt a，检查页面结构")

        anchors = soup.find_all(
            "a",
            href=True
        )

    for anchor in anchors:
        original_url = urljoin(
            source["base"],
            anchor.get("href", "")
        )

        if not valid_article(original_url):
            continue

        parsed = urlparse(original_url)

        # RSS 中保留日经中文网正式文章地址
        canonical_link = (
            source["canonical"] + parsed.path
        )

        title = clean_text(
            anchor.get_text(" ", strip=True)
        )

        if len(title) < 5:
            continue

        if canonical_link in seen:
            continue

        seen.add(canonical_link)

        results.append({
            "title": title,
            "link": canonical_link,
            "fetch_url": original_url,
            "published": date_from_url(original_url),
        })

    return results


# ============================================================
# 直接测试栏目入口
# ============================================================

def fetch_category():
    errors = []

    for source in SOURCES:
        logging.info("=" * 65)
        logging.info("测试入口：%s", source["name"])
        logging.info("地址：%s", source["base"])

        all_items = []
        seen = set()
        success = False

        for page in range(MAX_PAGES):
            if page == 0:
                url = source["base"] + CATEGORY_PATH
            else:
                url = (
                    source["base"]
                    + CATEGORY_PATH
                    + "?start="
                    + str(page * 20)
                )

            logging.info(
                "直接请求中国栏目第 %s 页",
                page + 1
            )

            soup = request_page(url)

            if soup is None:
                errors.append(
                    source["name"] + ": 页面访问失败"
                )

                if page == 0:
                    break

                continue

            items = extract_items(soup, source)

            logging.info(
                "本页识别文章：%s",
                len(items)
            )

            for item in items:
                if item["link"] in seen:
                    continue

                seen.add(item["link"])
                all_items.append(item)

            if items:
                success = True

            if len(all_items) >= MAX_ITEMS:
                break

            if not items:
                break

            time.sleep(2)

        if success and all_items:
            logging.info(
                "入口成功：%s，共找到 %s 篇新闻",
                source["name"],
                len(all_items)
            )

            return (
                all_items[:MAX_ITEMS],
                source
            )

        logging.warning(
            "%s 未能获取新闻",
            source["name"]
        )

    raise RuntimeError(
        "所有入口均未成功。诊断结果：" + "；".join(errors)
    )


# ============================================================
# 原生摘要
# ============================================================

def extract_native_summary(soup):
    for attr, value in [
        ("property", "og:description"),
        ("name", "description"),
        ("name", "twitter:description"),
    ]:
        node = soup.find(
            "meta",
            attrs={attr: value}
        )

        if node:
            summary = clean_text(
                node.get("content", "")
            )

            if len(summary) >= 25:
                return summary

    selectors = [
        ".item-page .introtext",
        ".article-intro",
        ".introtext",
        ".article__intro",
        ".article-introtext",
        ".itemIntroText",
        ".lead",
    ]

    for selector in selectors:
        node = soup.select_one(selector)

        if node:
            summary = clean_text(
                node.get_text(" ", strip=True)
            )

            if len(summary) >= 25:
                return summary

    return ""


# ============================================================
# 文章正文
# ============================================================

def extract_body(soup):
    # 日经简化版页面的正文容器
    container = soup.select_one("#contentDiv")

    if container is None:
        selectors = [
            ".item-page",
            ".article-content",
            ".articleBody",
            ".article-body",
            ".itemFullText",
            "#content",
            "main",
        ]

        for selector in selectors:
            node = soup.select_one(selector)

            if node and len(
                clean_text(node.get_text(" ", strip=True))
            ) > 150:
                container = node
                break

    if container is None:
        container = soup.body or soup

    for node in container.select(
        "script,style,nav,header,footer,aside,"
        ".related,.recommend,.share,.breadcrumb,"
        ".pagination,.tags,.article-info"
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

        if any(word in text for word in [
            "请登录",
            "免费注册",
            "免費註冊",
            "版权所有",
            "RSS订阅",
            "欢迎注册日经中文网",
        ]):
            continue

        seen.add(text)
        paragraphs.append(text)

    return paragraphs


def make_summary(paragraphs):
    if not paragraphs:
        return ""

    selected = []
    total = 0

    for paragraph in paragraphs:
        selected.append(paragraph)
        total += len(paragraph)

        if total >= 550:
            break

    summary = " ".join(selected)

    if len(summary) > 700:
        summary = summary[:700]

        stops = [
            summary.rfind("。"),
            summary.rfind("！"),
            summary.rfind("？"),
        ]

        last_stop = max(stops)

        if last_stop >= 150:
            summary = summary[:last_stop + 1]

    return summary


# ============================================================
# 文章发布时间
# ============================================================

def extract_published(soup, fallback):
    for attr, value in [
        ("property", "article:published_time"),
        ("name", "datePublished"),
        ("itemprop", "datePublished"),
        ("name", "pubdate"),
    ]:
        node = soup.find(
            "meta",
            attrs={attr: value}
        )

        if not node:
            continue

        date_value = node.get("content", "")

        try:
            dt = datetime.fromisoformat(
                date_value.replace("Z", "+00:00")
            )

            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)

            return dt

        except Exception:
            parsed = extract_date(date_value)

            if parsed:
                return parsed

    node = soup.find("time")

    if node:
        value = (
            node.get("datetime", "")
            or node.get_text(" ", strip=True)
        )

        parsed = extract_date(value)

        if parsed:
            return parsed

    return fallback or datetime.now(timezone.utc)


# ============================================================
# 读取文章
# ============================================================

def build_item(item, source):
    logging.info("处理文章：%s", item["title"])

    parsed = urlparse(item["fetch_url"])

    # 统一使用成功的栏目入口主机抓取文章
    detail_url = source["base"] + parsed.path + "?print=1"

    soup = request_page(detail_url)

    summary = ""
    published = item.get("published")

    if soup:
        summary = extract_native_summary(soup)

        if summary:
            logging.info("摘要来源：网页原生摘要")
        else:
            paragraphs = extract_body(soup)

            summary = make_summary(paragraphs)

            if summary:
                logging.info("摘要来源：正文多个段落概括")
            else:
                logging.warning("正文提取失败")

        published = extract_published(
            soup,
            published
        )

    if not summary:
        summary = item["title"]

    return {
        "title": item["title"],
        "link": item["link"],
        "description": summary,
        "published": published or datetime.now(timezone.utc),
    }


# ============================================================
# RSS 生成
# ============================================================

def add_text(parent, tag, value):
    node = ET.SubElement(parent, tag)
    node.text = str(value)
    return node


def write_rss(items):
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
        "日经中文网 - 中国"
    )

    add_text(
        channel,
        "link",
        CANONICAL_URL + CATEGORY_PATH
    )

    add_text(
        channel,
        "description",
        "日本经济新闻中文版：中国栏目最新新闻"
    )

    add_text(channel, "language", "zh-TW")

    add_text(
        channel,
        "generator",
        "GitHub Actions Nikkei China RSS"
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
    ET.indent(tree, space="  ")

    tree.write(
        FEED_FILE,
        encoding="utf-8",
        xml_declaration=True
    )

    logging.info("RSS 文件生成成功")
    logging.info("最终新闻数量：%s", len(items))


# ============================================================
# 主程序
# ============================================================

def main():
    logging.info("=" * 65)
    logging.info("日经中文网中国栏目 RSS")
    logging.info("方案：直接栏目入口 + AWS 备用入口")
    logging.info("=" * 65)

    all_items, source = fetch_category()

    final_items = []

    for index, item in enumerate(all_items, 1):
        logging.info(
            "处理第 %s/%s 篇",
            index,
            len(all_items)
        )

        try:
            result = build_item(item, source)
            final_items.append(result)

        except Exception:
            logging.exception(
                "文章处理失败：%s",
                item["title"]
            )

            final_items.append({
                "title": item["title"],
                "link": item["link"],
                "description": item["title"],
                "published": (
                    item.get("published")
                    or datetime.now(timezone.utc)
                ),
            })

        time.sleep(REQUEST_DELAY)

    if not final_items:
        raise RuntimeError("没有生成有效新闻")

    write_rss(final_items)

    logging.info("=" * 65)
    logging.info("RSS 制作完成")
    logging.info("使用入口：%s", source["name"])
    logging.info("新闻数量：%s", len(final_items))
    logging.info("=" * 65)


if __name__ == "__main__":
    main()
