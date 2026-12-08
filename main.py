
import logging
import re
import html
import time
from datetime import datetime, timezone
from email.utils import format_datetime
from urllib.parse import urljoin, urlparse
from xml.etree.ElementTree import Element, SubElement, ElementTree

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


# ============================================================
# 日经中文网：直接抓取网站生成 RSS
# 不读取官方 RSS
# ============================================================

BASE_URL = "https://cn.nikkei.com/"
OUTPUT_FILE = "feed.xml"

MAX_ITEMS = 50
MAX_CATEGORY_PAGES = 15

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
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": BASE_URL,
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

session = requests.Session()
session.headers.update(HEADERS)

retry = Retry(
    total=3,
    connect=3,
    read=3,
    backoff_factor=1,
    status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=["GET"]
)

adapter = HTTPAdapter(max_retries=retry)
session.mount("https://", adapter)
session.mount("http://", adapter)


def clean_text(value):
    if not value:
        return ""

    value = html.unescape(str(value))
    value = BeautifulSoup(value, "html.parser").get_text(" ", strip=True)
    value = re.sub(r"\s+", " ", value)

    return value.strip()


def normalize_url(url):
    if not url:
        return ""

    url = urljoin(BASE_URL, url)
    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https"):
        return ""

    if parsed.netloc.lower() not in (
        "cn.nikkei.com",
        "www.cn.nikkei.com"
    ):
        return ""

    return parsed._replace(
        scheme="https",
        netloc="cn.nikkei.com",
        query="",
        fragment=""
    ).geturl()


def is_article_url(url):
    if not url:
        return False

    parsed = urlparse(url)
    path = parsed.path.lower()

    if not path.endswith(".html"):
        return False

    excluded = [
        "/rss.html",
        "/component/",
        "/about",
        "/contact",
        "/privacy",
        "/search",
    ]

    return not any(x in path for x in excluded)


def get_page(url):
    try:
        response = session.get(url, timeout=(15, 30))

        logging.info(
            "网页访问：HTTP %s | %s | %d字节",
            response.status_code,
            response.url,
            len(response.content)
        )

        response.raise_for_status()

        if len(response.content) < 1000:
            logging.warning("网页内容过短，可能不是正常页面：%s", url)
            return None

        return BeautifulSoup(response.content, "html.parser")

    except Exception as e:
        logging.warning("网页抓取失败：%s | %s", url, e)
        return None


def discover_category_pages(soup):
    """
    从首页导航自动发现栏目页面。
    不预设不存在或未经验证的栏目地址。
    """
    results = []
    seen = set()

    selectors = [
        "nav a[href]",
        ".menu a[href]",
        ".navigation a[href]",
        ".navbar a[href]",
        "header a[href]",
    ]

    for selector in selectors:
        for a in soup.select(selector):
            href = normalize_url(a.get("href", ""))

            if not href or href in seen:
                continue

            if href == BASE_URL:
                continue

            if not href.endswith(".html"):
                continue

            if is_article_url(href):
                continue

            seen.add(href)
            results.append(href)

    logging.info("从首页导航发现栏目页面：%d个", len(results))

    return results[:MAX_CATEGORY_PAGES]


def extract_list_articles(soup, source_url):
    """
    从栏目列表提取文章。
    日经中文网列表结构使用 dt a。
    """
    results = []
    seen = set()

    for a in soup.select("dt a[href]"):
        title = clean_text(a.get_text(" ", strip=True))
        link = normalize_url(a.get("href", ""))

        if not title or not is_article_url(link):
            continue

        if link in seen:
            continue

        seen.add(link)

        results.append({
            "title": title,
            "link": link,
        })

    # 备用结构：如果页面没有 dt a，再尝试文章列表常见结构
    if not results:
        selectors = [
            ".article-list a[href]",
            ".news-list a[href]",
            ".item-list a[href]",
            "article a[href]",
            "h2 a[href]",
            "h3 a[href]",
        ]

        for selector in selectors:
            for a in soup.select(selector):
                title = clean_text(a.get_text(" ", strip=True))
                link = normalize_url(a.get("href", ""))

                if not title or not is_article_url(link):
                    continue

                if link in seen:
                    continue

                seen.add(link)
                results.append({
                    "title": title,
                    "link": link,
                })

            if results:
                break

    logging.info(
        "栏目页面提取文章：%d篇 | %s",
        len(results),
        source_url
    )

    return results


def extract_meta(soup, attr, name):
    tag = soup.find("meta", attrs={attr: name})

    if tag and tag.get("content"):
        return clean_text(tag["content"])

    return ""


def extract_native_summary(soup):
    """
    第一优先级：网页原生摘要、导语。
    """
    candidates = [
        extract_meta(soup, "property", "og:description"),
        extract_meta(soup, "name", "description"),
        extract_meta(soup, "name", "twitter:description"),
    ]

    selectors = [
        ".article-intro",
        ".article-summary",
        ".article-lead",
        ".article_lead",
        ".intro",
        ".summary",
        ".lead",
        ".itemIntro",
        ".item-intro",
        ".articleHeader p",
        ".article-header p",
    ]

    for selector in selectors:
        for node in soup.select(selector):
            text = clean_text(node.get_text(" ", strip=True))
            if 30 <= len(text) <= 1500:
                candidates.append(text)

    for text in candidates:
        if len(text) >= 30:
            # 排除明显只是网站通用介绍的内容
            if "日经中文网是" in text and len(text) < 150:
                continue
            return text

    return ""


def extract_body_paragraphs(soup):
    """
    提取文章正文段落。
    """
    selectors = [
        "#articleBody",
        "#article-body",
        ".articleBody",
        ".article-body",
        ".article-content",
        ".article_content",
        ".content-text",
        ".articleText",
        ".item-page",
        "article",
        "main",
    ]

    containers = []

    for selector in selectors:
        containers.extend(soup.select(selector))

    for container in containers:
        paragraphs = []

        for p in container.find_all("p"):
            text = clean_text(p.get_text(" ", strip=True))

            if len(text) < 35:
                continue

            if text not in paragraphs:
                paragraphs.append(text)

        if len(paragraphs) >= 2:
            return paragraphs

    paragraphs = []

    for p in soup.find_all("p"):
        text = clean_text(p.get_text(" ", strip=True))

        if len(text) >= 45 and text not in paragraphs:
            paragraphs.append(text)

    return paragraphs


def generate_summary(paragraphs):
    """
    没有原生摘要时，从正文不同位置选取信息概括全文。
    """
    excluded = [
        "版权声明",
        "责任编辑",
        "分享到",
        "相关阅读",
        "订阅电子报",
        "日经中文网微信",
        "广告",
    ]

    useful = []

    for p in paragraphs:
        if len(p) < 35:
            continue

        if any(word in p for word in excluded):
            continue

        useful.append(p)

    if not useful:
        return ""

    if len(useful) <= 3:
        selected = useful
    else:
        selected = [
            useful[0],
            useful[len(useful) // 2],
            useful[-1],
        ]

    summary = " ".join(selected)
    summary = re.sub(r"\s+", " ", summary).strip()

    if len(summary) > 450:
        summary = summary[:447].rstrip("，。；、 ") + "……"

    return summary


def extract_publish_time(soup):
    """
    尝试读取网页发布时间。
    """
    candidates = [
        ("property", "article:published_time"),
        ("name", "pubdate"),
        ("name", "date"),
        ("name", "publishdate"),
    ]

    for attr, name in candidates:
        tag = soup.find("meta", attrs={attr: name})

        if tag and tag.get("content"):
            value = tag["content"].strip()

            try:
                dt = datetime.fromisoformat(
                    value.replace("Z", "+00:00")
                )

                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)

                return format_datetime(dt.astimezone(timezone.utc))
            except Exception:
                pass

    return format_datetime(datetime.now(timezone.utc))


def fetch_article(article):
    url = article["link"]

    soup = get_page(url)

    if not soup:
        return None

    # 使用网页标题校正列表标题
    title = article["title"]

    for selector in [
        "h1",
        ".article-title",
        ".article_title",
        ".page-title",
    ]:
        node = soup.select_one(selector)

        if node:
            candidate = clean_text(node.get_text(" ", strip=True))

            if len(candidate) >= 4:
                title = candidate
                break

    # 第一优先级：网页原生摘要
    summary = extract_native_summary(soup)

    if summary:
        logging.info(
            "使用网页原生摘要：%s | %d字",
            title,
            len(summary)
        )
    else:
        # 第二优先级：正文概括
        paragraphs = extract_body_paragraphs(soup)
        summary = generate_summary(paragraphs)

        logging.info(
            "正文概括摘要：%s | 段落%d个 | 摘要%d字",
            title,
            len(paragraphs),
            len(summary)
        )

    if not summary:
        logging.warning("该文章未能提取摘要：%s", url)
        summary = "暂未能提取该文章的内容摘要。"

    return {
        "title": title,
        "link": url,
        "description": summary,
        "pubDate": extract_publish_time(soup),
    }


def write_feed(items):
    rss = Element("rss", {"version": "2.0"})
    channel = SubElement(rss, "channel")

    SubElement(channel, "title").text = "日经中文网"
    SubElement(channel, "link").text = BASE_URL
    SubElement(channel, "description").text = (
        "日经中文网新闻。直接抓取网站栏目和文章页面，"
        "优先使用网页原生摘要，没有时根据正文生成概述。"
    )
    SubElement(channel, "language").text = "zh-cn"
    SubElement(channel, "lastBuildDate").text = format_datetime(
        datetime.now(timezone.utc)
    )

    for item in items:
        node = SubElement(channel, "item")

        SubElement(node, "title").text = item["title"]
        SubElement(node, "link").text = item["link"]

        SubElement(
            node,
            "guid",
            {"isPermaLink": "true"}
        ).text = item["link"]

        SubElement(node, "description").text = item["description"]
        SubElement(node, "pubDate").text = item["pubDate"]

    ElementTree(rss).write(
        OUTPUT_FILE,
        encoding="utf-8",
        xml_declaration=True
    )


def main():
    logging.info("=" * 55)
    logging.info("开始直接抓取日经中文网")
    logging.info("本程序不读取官方 RSS")
    logging.info("=" * 55)

    homepage = get_page(BASE_URL)

    if not homepage:
        raise RuntimeError("日经中文网首页无法访问。")

    # 先抓首页新闻
    articles = extract_list_articles(homepage, BASE_URL)

    # 自动发现首页导航中的栏目页面
    category_pages = discover_category_pages(homepage)

    # 抓取栏目页面
    for category_url in category_pages:
        if len(articles) >= MAX_ITEMS:
            break

        soup = get_page(category_url)

        if not soup:
            continue

        new_articles = extract_list_articles(soup, category_url)
        articles.extend(new_articles)

        time.sleep(0.5)

    # 去重
    unique_articles = []
    seen = set()

    for article in articles:
        if article["link"] in seen:
            continue

        seen.add(article["link"])
        unique_articles.append(article)

    unique_articles = unique_articles[:MAX_ITEMS]

    logging.info("列表抓取完成，共发现新闻：%d篇", len(unique_articles))

    if not unique_articles:
        raise RuntimeError(
            "没有发现新闻链接。请检查首页和栏目页面的访问日志。"
        )

    # 逐篇抓取文章和摘要
    items = []

    for index, article in enumerate(unique_articles, 1):
        logging.info(
            "正在处理第%d/%d篇：%s",
            index,
            len(unique_articles),
            article["title"]
        )

        item = fetch_article(article)

        if item:
            items.append(item)

        time.sleep(0.5)

    if not items:
        raise RuntimeError("文章内容抓取失败，未生成 RSS。")

    write_feed(items)

    summary_count = sum(
        1 for item in items
        if item["description"] != "暂未能提取该文章的内容摘要。"
    )

    logging.info("=" * 55)
    logging.info("RSS生成成功")
    logging.info("新闻总数：%d", len(items))
    logging.info("成功提取摘要：%d", summary_count)
    logging.info("RSS文件：%s", OUTPUT_FILE)
    logging.info("=" * 55)


if __name__ == "__main__":
    main()
