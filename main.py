
import os
import re
import time
import logging
import requests
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, parse_qs, urlencode, urlunparse
from email.utils import format_datetime
from datetime import datetime, timezone
from html import unescape

# ============================================================
# 日经中文网：中国栏目 RSS
# 来源：https://zh.cn.nikkei.com/china.html
# 不读取官方 RSS
# ============================================================

BASE_URL = "https://zh.cn.nikkei.com"
CATEGORY_URL = BASE_URL + "/china.html"
FEED_FILE = "feed.xml"

MAX_ITEMS = 30
MAX_PAGES = 3
REQUEST_DELAY = 0.6

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;"
        "q=0.9,image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "zh-TW,zh-CN;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": CATEGORY_URL,
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

session = requests.Session()
session.headers.update(HEADERS)


def clean_text(value):
    if not value:
        return ""
    value = unescape(str(value))
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def get_soup(url):
    try:
        response = session.get(url, timeout=30)
        logging.info(
            "请求：%s | HTTP %s | %s 字节",
            url,
            response.status_code,
            len(response.content)
        )
        response.raise_for_status()
        response.encoding = response.apparent_encoding or "utf-8"
        return BeautifulSoup(response.text, "html.parser")
    except Exception as e:
        logging.warning("请求失败：%s | %s", url, e)
        return None


def is_china_article(url):
    """
    只接受中国栏目下的具体文章。
    过滤 china.html 等栏目入口和其他栏目链接。
    """
    parsed = urlparse(url)
    host = parsed.netloc.lower()

    if host and not (
        host == "zh.cn.nikkei.com"
        or host.endswith(".zh.cn.nikkei.com")
    ):
        return False

    path = parsed.path.lower()

    if not path.endswith(".html"):
        return False

    if not path.startswith("/china/"):
        return False

    parts = [p for p in path.split("/") if p]

    # 典型文章地址类似：
    # /china/ceconomy/12345-2026-12-08-10-00-00.html
    # 排除只有栏目层级的链接
    if len(parts) < 3:
        filename = parts[-1] if parts else ""
        if not re.search(r"\d{4,}", filename):
            return False

    # 排除明显的栏目页
    filename = parts[-1] if parts else ""
    if filename in (
        "china.html",
        "index.html",
        "ceconomy.html",
        "politicsasociety.html",
    ):
        return False

    return True


def get_article_container(anchor):
    """
    从新闻链接向上寻找最合适的新闻卡片容器。
    """
    for parent in anchor.parents:
        if parent.name not in ("li", "article", "div", "section"):
            continue

        text = clean_text(parent.get_text(" ", strip=True))

        if 35 <= len(text) <= 1800:
            links = parent.find_all("a", href=True)
            article_links = [
                a for a in links
                if is_china_article(urljoin(BASE_URL, a["href"]))
            ]

            if len(article_links) <= 2:
                return parent

    return anchor.parent


def extract_date(text):
    if not text:
        return None

    patterns = [
        r"(20\d{2})[年/\-.](\d{1,2})[月/\-.](\d{1,2})日?",
        r"(20\d{2})(\d{2})(\d{2})",
    ]

    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            try:
                year, month, day = map(int, match.groups())
                return datetime(
                    year, month, day,
                    tzinfo=timezone.utc
                )
            except ValueError:
                pass

    return None


def extract_category_items(soup):
    """
    从中国栏目页提取新闻标题、链接和栏目页已有摘要。
    """
    results = []
    seen = set()

    for anchor in soup.find_all("a", href=True):
        url = urljoin(BASE_URL, anchor["href"])
        url = url.split("#")[0]

        if not is_china_article(url):
            continue

        title = clean_text(anchor.get_text(" ", strip=True))

        if not title or len(title) < 5:
            continue

        if url in seen:
            continue

        seen.add(url)

        container = get_article_container(anchor)
        container_text = clean_text(
            container.get_text(" ", strip=True)
        )

        # 从卡片文字中去除标题和日期，保留可能存在的原生摘要
        summary = container_text.replace(title, "", 1).strip()
        summary = re.sub(
            r"20\d{2}[年/\-.]\d{1,2}[月/\-.]\d{1,2}日?",
            "",
            summary
        )
        summary = clean_text(summary)

        # 太短或明显只是重复标题时，不视为有效摘要
        if summary == title or len(summary) < 25:
            summary = ""

        published = extract_date(container_text)

        results.append({
            "title": title,
            "link": url,
            "category_summary": summary[:600],
            "published": published,
        })

    return results


def get_page_with_start(start):
    if start == 0:
        return CATEGORY_URL

    return CATEGORY_URL + "?start=" + str(start)


def extract_native_summary(soup):
    """
    优先使用文章网页自身提供的摘要。
    """
    selectors = [
        ("meta", {"property": "og:description"}),
        ("meta", {"name": "description"}),
        ("meta", {"name": "twitter:description"}),
    ]

    for tag, attrs in selectors:
        node = soup.find(tag, attrs=attrs)
        if node:
            value = clean_text(node.get("content", ""))
            if len(value) >= 25:
                return value

    # Joomla 常见的摘要区域
    intro_selectors = [
        ".item-page .introtext",
        ".article-intro",
        ".introtext",
        ".article__intro",
        ".article-introtext",
        ".itemIntroText",
        ".lead",
    ]

    for selector in intro_selectors:
        node = soup.select_one(selector)
        if node:
            value = clean_text(node.get_text(" ", strip=True))
            if len(value) >= 25:
                return value

    return ""


def extract_article_body(soup):
    """
    提取文章正文段落，排除导航、推荐、页脚等内容。
    """
    selectors = [
        ".item-page",
        ".article-content",
        ".articleBody",
        ".article-body",
        ".itemFullText",
        "#content",
        "main",
    ]

    container = None

    for selector in selectors:
        node = soup.select_one(selector)
        if node and len(clean_text(node.get_text(" ", strip=True))) > 200:
            container = node
            break

    if container is None:
        container = soup.body or soup

    for node in container.select(
        "script, style, nav, header, footer, aside, "
        ".related, .recommend, .share, .breadcrumb, "
        ".pagination, .tags, .article-info"
    ):
        node.decompose()

    paragraphs = []

    for p in container.find_all(["p", "div"]):
        text = clean_text(p.get_text(" ", strip=True))

        if len(text) < 35:
            continue

        if text in paragraphs:
            continue

        # 排除明显的导航和版权文字
        if any(word in text for word in (
            "请登录",
            "免费注册",
            "欢迎注册日经中文网",
            "版权所有",
            "隐私政策",
            "RSS订阅",
        )):
            continue

        paragraphs.append(text)

    # 优先选取多个有实质内容的段落
    selected = []
    total = 0

    for text in paragraphs:
        if len(text) > 1200:
            text = text[:1200]

        selected.append(text)
        total += len(text)

        if total >= 900:
            break

    return selected


def make_fallback_summary(paragraphs):
    """
    没有网页原生摘要时，从正文多个段落提取内容，
    尽量覆盖文章的主要信息，而不是只摘一句话。
    """
    if not paragraphs:
        return ""

    selected = []
    total = 0

    for paragraph in paragraphs:
        paragraph = clean_text(paragraph)

        if len(paragraph) < 25:
            continue

        selected.append(paragraph)
        total += len(paragraph)

        if total >= 450:
            break

    summary = " ".join(selected)

    if len(summary) > 650:
        summary = summary[:650].rsplit("。", 1)[0]
        if len(summary) < 120:
            summary = summary[:650]

    return summary


def extract_published_date(soup, fallback=None):
    """
    优先使用文章页面提供的发布时间。
    """
    meta_names = [
        "article:published_time",
        "datePublished",
        "pubdate",
    ]

    for name in meta_names:
        node = soup.find(
            "meta",
            attrs={
                "property": name
            }
        ) or soup.find(
            "meta",
            attrs={
                "name": name
            }
        )

        if node:
            value = node.get("content", "")
            try:
                dt = datetime.fromisoformat(
                    value.replace("Z", "+00:00")
                )
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt
            except Exception:
                parsed = extract_date(value)
                if parsed:
                    return parsed

    time_node = soup.find("time")
    if time_node:
        value = time_node.get("datetime", "") or time_node.get_text(
            " ", strip=True
        )
        parsed = extract_date(value)
        if parsed:
            return parsed

    # 从页面正文中的日期寻找
    text = clean_text(soup.get_text(" ", strip=True))
    parsed = extract_date(text[:1200])

    return parsed or fallback or datetime.now(timezone.utc)


def build_item(item):
    logging.info("读取文章：%s", item["title"])

    soup = get_soup(item["link"])

    summary = ""
    published = item.get("published")

    if soup:
        # 第一优先级：文章页面原生摘要
        summary = extract_native_summary(soup)

        if summary:
            logging.info("摘要来源：文章网页原生摘要")
        else:
            logging.info("文章页面没有可用原生摘要，尝试提取正文")
            paragraphs = extract_article_body(soup)
            summary = make_fallback_summary(paragraphs)

            if summary:
                logging.info("摘要来源：正文多个段落提取")
            else:
                logging.warning("正文摘要提取失败")

        published = extract_published_date(soup, published)

    # 如果文章页暂时无法访问，使用栏目页已有摘要
    if not summary:
        summary = item.get("category_summary", "")

    if not summary:
        summary = item["title"]

    return {
        "title": item["title"],
        "link": item["link"],
        "description": summary,
        "published": published or datetime.now(timezone.utc),
    }


def add_text(parent, tag, value):
    node = ET.SubElement(parent, tag)
    node.text = str(value)
    return node


def write_rss(items):
    rss = ET.Element("rss", {
        "version": "2.0",
        "{" + "http://www.w3.org/XML/1998/namespace" + "}lang": "zh-TW",
    })

    channel = ET.SubElement(rss, "channel")

    add_text(channel, "title", "日经中文网 - 中国")
    add_text(channel, "link", CATEGORY_URL)
    add_text(
        channel,
        "description",
        "日本经济新闻中文版：中国栏目最新新闻"
    )
    add_text(channel, "language", "zh-TW")
    add_text(channel, "generator", "GitHub Actions Nikkei RSS")

    now = datetime.now(timezone.utc)
    add_text(channel, "lastBuildDate", format_datetime(now))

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
    ET.indent(tree, space="  ", level=0)

    tree.write(
        FEED_FILE,
        encoding="utf-8",
        xml_declaration=True
    )

    logging.info("RSS 已生成：%s", FEED_FILE)
    logging.info("RSS 新闻数量：%s", len(items))


def main():
    logging.info("=" * 65)
    logging.info("开始抓取日经中文网：中国栏目")
    logging.info("来源：%s", CATEGORY_URL)
    logging.info("不读取官方 RSS")
    logging.info("=" * 65)

    all_items = []
    seen = set()

    # 首页及可能存在的后续分页
    for page in range(MAX_PAGES):
        start = page * 20
        url = get_page_with_start(start)

        logging.info("读取中国栏目第 %s 页：%s", page + 1, url)

        soup = get_soup(url)

        if not soup:
            if page == 0:
                raise RuntimeError("中国栏目首页无法访问")
            break

        items = extract_category_items(soup)

        logging.info(
            "本页识别到 %s 篇中国栏目文章",
            len(items)
        )

        new_count = 0

        for item in items:
            if item["link"] in seen:
                continue

            seen.add(item["link"])
            all_items.append(item)
            new_count += 1

        logging.info("本页新增新闻：%s", new_count)

        if len(all_items) >= MAX_ITEMS:
            break

        if not items or new_count == 0:
            break

        time.sleep(REQUEST_DELAY)

    if not all_items:
        raise RuntimeError(
            "没有识别到中国栏目文章。为避免覆盖旧 RSS，本次不生成 feed.xml。"
        )

    logging.info("栏目文章总数：%s", len(all_items))

    # 按栏目页识别的顺序处理，最多 30 篇
    all_items = all_items[:MAX_ITEMS]

    final_items = []

    for index, item in enumerate(all_items, 1):
        logging.info(
            "处理第 %s/%s 篇：%s",
            index,
            len(all_items),
            item["title"]
        )

        try:
            final_items.append(build_item(item))
        except Exception as e:
            logging.warning(
                "文章处理失败，保留栏目页信息：%s | %s",
                item["title"],
                e
            )

            final_items.append({
                "title": item["title"],
                "link": item["link"],
                "description": (
                    item.get("category_summary")
                    or item["title"]
                ),
                "published": (
                    item.get("published")
                    or datetime.now(timezone.utc)
                ),
            })

        time.sleep(REQUEST_DELAY)

    if not final_items:
        raise RuntimeError("文章处理后没有有效 RSS 内容")

    write_rss(final_items)

    logging.info("=" * 65)
    logging.info("日经中文网中国栏目 RSS 制作完成")
    logging.info("最终新闻数量：%s", len(final_items))
    logging.info("输出文件：feed.xml")
    logging.info("=" * 65)


if __name__ == "__main__":
    main()
