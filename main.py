
import re
import os
import logging
import html
import hashlib
import requests
import feedparser
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse
from datetime import datetime, timezone
from email.utils import format_datetime

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

BASE = "https://cn.nikkei.com/"
OFFICIAL_RSS = "https://cn.nikkei.com/rss.html"
OUTPUT = "feed.xml"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/132.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9"
}

session = requests.Session()
session.headers.update(HEADERS)

articles = {}
visited = set()


def get_page(url, timeout=25):
    try:
        r = session.get(url, timeout=timeout)
        r.raise_for_status()
        r.encoding = r.apparent_encoding or "utf-8"
        return r.text
    except Exception as e:
        logging.warning("读取失败 %s: %s", url, e)
        return ""


def clean_text(value):
    if not value:
        return ""
    value = html.unescape(str(value))
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def valid_article_url(url):
    p = urlparse(url)

    if p.netloc and not (
        p.netloc == "cn.nikkei.com"
        or p.netloc.endswith(".cn.nikkei.com")
    ):
        return False

    path = p.path.lower()

    if not path.endswith(".html"):
        return False

    blocked = [
        "rss", "search", "login", "register",
        "contact", "about", "tag", "author",
        "category", "index", "sitemap"
    ]

    if any(x in path for x in blocked):
        return False

    return True


def get_native_summary(soup):
    selectors = [
        'meta[property="og:description"]',
        'meta[name="description"]',
        'meta[name="twitter:description"]'
    ]

    for selector in selectors:
        tag = soup.select_one(selector)
        if tag:
            value = clean_text(tag.get("content", ""))
            if len(value) >= 25:
                return value

    selectors = [
        ".article-intro",
        ".article-summary",
        ".intro",
        ".summary",
        ".description",
        ".item-intro"
    ]

    for selector in selectors:
        tag = soup.select_one(selector)
        if tag:
            value = clean_text(tag.get_text(" ", strip=True))
            if len(value) >= 25:
                return value

    return ""


def generate_summary(soup):
    selectors = [
        "#article-content",
        ".article-content",
        ".articleBody",
        ".article-body",
        ".item-page",
        "article",
        "main"
    ]

    container = None

    for selector in selectors:
        candidate = soup.select_one(selector)
        if candidate and len(candidate.get_text(strip=True)) > 150:
            container = candidate
            break

    if container is None:
        container = soup.body or soup

    paragraphs = []

    for p in container.select("p"):
        text = clean_text(p.get_text(" ", strip=True))

        if len(text) < 25:
            continue

        if any(x in text for x in [
            "版权声明", "责任编辑", "相关阅读",
            "上一篇", "下一篇", "分享到",
            "日经中文网微信"
        ]):
            continue

        paragraphs.append(text)

    if not paragraphs:
        return ""

    # 从文章不同位置提取内容，避免只截取正文某一句。
    selected = []

    indexes = [0]

    if len(paragraphs) >= 3:
        indexes.append(len(paragraphs) // 2)

    if len(paragraphs) >= 2:
        indexes.append(len(paragraphs) - 1)

    for index in indexes:
        value = paragraphs[index]
        if value not in selected:
            selected.append(value)

    summary = " ".join(selected)
    summary = re.sub(r"\s+", " ", summary).strip()

    if len(summary) > 420:
        summary = summary[:420].rsplit("。", 1)[0] + "。"

    return summary


def get_date(soup):
    selectors = [
        'meta[property="article:published_time"]',
        'meta[name="publishdate"]',
        'meta[name="date"]',
        'meta[property="og:updated_time"]'
    ]

    for selector in selectors:
        tag = soup.select_one(selector)
        if tag:
            value = tag.get("content", "")
            try:
                return datetime.fromisoformat(
                    value.replace("Z", "+00:00")
                ).astimezone(timezone.utc)
            except Exception:
                pass

    for selector in [
        "time",
        ".article-date",
        ".date",
        ".published"
    ]:
        tag = soup.select_one(selector)
        if tag:
            value = tag.get("datetime") or tag.get_text(" ", strip=True)

            for fmt in [
                "%Y-%m-%d",
                "%Y/%m/%d",
                "%Y-%m-%d %H:%M",
                "%Y/%m/%d %H:%M"
            ]:
                try:
                    return datetime.strptime(
                        value.strip(), fmt
                    ).replace(tzinfo=timezone.utc)
                except Exception:
                    pass

    return datetime.now(timezone.utc)


def add_article(title, link, summary="", published=None):
    title = clean_text(title)
    link = link.split("#")[0]

    if not title or not valid_article_url(link):
        return

    if link in articles:
        old = articles[link]

        if len(summary) > len(old["summary"]):
            old["summary"] = summary

        return

    articles[link] = {
        "title": title,
        "link": link,
        "summary": summary,
        "published": published or datetime.now(timezone.utc)
    }


def collect_official_rss():
    logging.info("读取日经中文网官方 RSS")

    content = get_page(OFFICIAL_RSS)

    if not content:
        return

    feed = feedparser.parse(content)

    logging.info("官方 RSS 找到 %d 篇新闻", len(feed.entries))

    for entry in feed.entries:
        title = clean_text(entry.get("title", ""))
        link = entry.get("link", "")

        summary = clean_text(
            entry.get("summary", "")
            or entry.get("description", "")
        )

        published = datetime.now(timezone.utc)

        if entry.get("published_parsed"):
            import calendar
            published = datetime.fromtimestamp(
                calendar.timegm(entry.published_parsed),
                timezone.utc
            )

        add_article(title, link, summary, published)


def collect_homepage():
    logging.info("抓取日经中文网首页")

    page = get_page(BASE)

    if not page:
        logging.error("首页读取失败")
        return

    soup = BeautifulSoup(page, "html.parser")

    category_urls = set([BASE])

    for a in soup.select("a[href]"):
        url = urljoin(BASE, a.get("href", "")).split("#")[0]

        if not url.startswith("https://cn.nikkei.com/"):
            continue

        if valid_article_url(url):
            title = clean_text(a.get_text(" ", strip=True))
            if title:
                add_article(title, url)

        elif url.endswith(".html") and url != OFFICIAL_RSS:
            category_urls.add(url)

    logging.info("发现栏目页面 %d 个", len(category_urls))

    # 只访问首页导航中发现的栏目，避免无边界爬取。
    for category_url in list(category_urls)[:35]:
        if category_url in visited:
            continue

        visited.add(category_url)

        page = get_page(category_url)
        if not page:
            continue

        sub = BeautifulSoup(page, "html.parser")

        for a in sub.select("a[href]"):
            url = urljoin(category_url, a.get("href", "")).split("#")[0]

            if not valid_article_url(url):
                continue

            title = clean_text(a.get_text(" ", strip=True))

            if title:
                add_article(title, url)


def complete_articles():
    logging.info("补充抓取文章摘要和发布时间")

    for index, item in enumerate(list(articles.values()), 1):
        if index > 100:
            break

        if item["summary"] and len(item["summary"]) > 40:
            continue

        page = get_page(item["link"])

        if not page:
            continue

        soup = BeautifulSoup(page, "html.parser")

        # 优先使用网页原有摘要。
        native = get_native_summary(soup)

        if native:
            item["summary"] = native
        else:
            item["summary"] = generate_summary(soup)

        item["published"] = get_date(soup)

        logging.info(
            "文章 %d/%d：%s",
            index, min(len(articles), 100), item["title"]
        )


def write_feed():
    root = ET.Element("rss", version="2.0")

    channel = ET.SubElement(root, "channel")

    ET.SubElement(channel, "title").text = "日经中文网 RSS"
    ET.SubElement(channel, "link").text = BASE
    ET.SubElement(channel, "description").text = (
        "日经中文网最新新闻，包含日本、中国、国际、"
        "经济、产业及商业等新闻报道。"
    )
    ET.SubElement(channel, "language").text = "zh-cn"
    ET.SubElement(channel, "generator").text = "GitHub Actions"

    sorted_items = sorted(
        articles.values(),
        key=lambda x: x["published"],
        reverse=True
    )

    for data in sorted_items[:100]:
        item = ET.SubElement(channel, "item")

        ET.SubElement(item, "title").text = data["title"]
        ET.SubElement(item, "link").text = data["link"]
        ET.SubElement(item, "guid", isPermaLink="true").text = data["link"]

        ET.SubElement(item, "description").text = (
            data["summary"] or data["title"]
        )

        ET.SubElement(item, "pubDate").text = format_datetime(
            data["published"]
        )

    ET.indent(root, space="  ")

    ET.ElementTree(root).write(
        OUTPUT,
        encoding="utf-8",
        xml_declaration=True
    )

    logging.info("RSS 生成完成，共 %d 篇新闻", min(len(sorted_items), 100))


def main():
    logging.info("=" * 55)
    logging.info("开始抓取日经中文网")
    logging.info("=" * 55)

    collect_official_rss()
    collect_homepage()
    complete_articles()
    write_feed()

    if not articles:
        raise RuntimeError(
            "没有抓取到任何新闻，请检查网站访问情况"
        )

    logging.info("任务成功，新闻总数：%d", len(articles))


if __name__ == "__main__":
    main()
