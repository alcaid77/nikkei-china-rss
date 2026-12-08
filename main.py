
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
# 日经中文网 RSS
# 直接抓取网站，不读取官方 RSS
# 使用日经中文网 AWS 备用域名
# ============================================================

SITE_HOST = "elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com"
BASE_URL = f"https://{SITE_HOST}/"

OUTPUT_FILE = "feed.xml"

MAX_ITEMS = 50
MAX_CATEGORY_PAGES = 20

CATEGORY_URLS = [
    "https://elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com/china/ceconomy.html",
    "https://elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com/china.html",
    "https://elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com/politicsaeconomy/politicsasociety.html",
    "https://elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com/industry/itelectric-appliance.html",
]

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

    allowed_hosts = {
        SITE_HOST,
        "cn.nikkei.com",
        "www.cn.nikkei.com",
    }

    if parsed.netloc.lower() not in allowed_hosts:
        return ""

    # 将原域名链接统一转换为备用域名
    return parsed._replace(
        scheme="https",
        netloc=SITE_HOST,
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
        "/about",
        "/contact",
        "/privacy",
        "/search",
        "/login",
    ]

    if any(x in path for x in excluded):
        return False

    # 日经文章链接通常包含数字编号和日期
    filename = path.rsplit("/", 1)[-1]

    if re.search(r"\d{4,}-\d{4}-\d{2}-\d{2}", filename):
        return True

    return False


def get_page(url):
    try:
        response = session.get(url, timeout=(20, 35))

        logging.info(
            "网页访问：HTTP %s | %s | %d字节 | %s",
            response.status_code,
            response.url,
            len(response.content),
            response.headers.get("Content-Type", "")
        )

        response.raise_for_status()

        if response.status_code != 200:
            logging.warning("页面不是正常 HTTP 200：%s", url)
            return None

        if len(response.content) < 1000:
            logging.warning("网页内容过短：%s", url)
            return None

        soup = BeautifulSoup(response.content, "html.parser")

        page_title = clean_text(
            soup.title.get_text(" ", strip=True)
        ) if soup.title else ""

        logging.info("网页标题：%s", page_title[:100])

        return soup

    except Exception as e:
        logging.warning("网页抓取失败：%s | %s", url, e)
        return None


def discover_category_pages(soup):
    results = []
    seen = set()

    selectors = [
        "nav a[href]",
        "header a[href]",
        ".menu a[href]",
        ".navigation a[href]",
        ".navbar a[href]",
        ".moduletable a[href]",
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

    logging.info("首页导航发现栏目：%d个", len(results))

    return results[:MAX_CATEGORY_PAGES]


def extract_list_articles(soup, source_url):
    results = []
    seen = set()

    # 优先尝试日经页面常见的 dt a 结构
    selectors = [
        "dt a[href]",
        "dd a[href]",
        ".article-list a[href]",
        ".news-list a[href]",
        ".item-list a[href]",
        "article a[href]",
        "h2 a[href]",
        "h3 a[href]",
        "a[href]",
    ]

    for selector in selectors:
        found = 0

        for a in soup.select(selector):
            title = clean_text(a.get_text(" ", strip=True))
            link = normalize_url(a.get("href", ""))

            if not title or len(title) < 5:
                continue

            if not is_article_url(link):
                continue

            if link in seen:
                continue

            seen.add(link)

            results.append({
                "title": title,
                "link": link,
            })

            found += 1

        if found:
            logging.info(
                "使用选择器 %s 找到 %d 篇文章",
                selector,
                found
            )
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
    # 第一优先级：网页原生摘要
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
        if len(text) < 30:
            continue

        if "日经中文网是" in text and len(text) < 150:
            continue

        return text

    return ""


def extract_body_paragraphs(soup):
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

    for selector in selectors:
        container = soup.select_one(selector)

        if not container:
            continue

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
    # 没有网页原生摘要时，根据正文不同位置概括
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

                return format_datetime(
                    dt.astimezone(timezone.utc)
                )
            except Exception:
                pass

    # 尝试从页面中寻找日期
    text = soup.get_text(" ", strip=True)

    match = re.search(
        r"(20\d{2})[年./-](\d{1,2})[月./-](\d{1,2})日?",
        text
    )

    if match:
        try:
            dt = datetime(
                int(match.group(1)),
                int(match.group(2)),
                int(match.group(3)),
                tzinfo=timezone.utc
            )
            return format_datetime(dt)
        except Exception:
            pass

    return format_datetime(datetime.now(timezone.utc))


def fetch_article(article):
    url = article["link"]

    soup = get_page(url)

    if not soup:
        return None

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

    # 优先采用网页原生摘要
    summary = extract_native_summary(soup)

    if summary:
        logging.info(
            "采用网页原生摘要：%s | %d字",
            title,
            len(summary)
        )
    else:
        paragraphs = extract_body_paragraphs(soup)
        summary = generate_summary(paragraphs)

        logging.info(
            "正文概括：%s | 正文段落%d个 | 摘要%d字",
            title,
            len(paragraphs),
            len(summary)
        )

    if not summary:
        logging.warning("没有提取到摘要：%s", url)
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
        "日经中文网新闻。直接抓取网站栏目及文章页面，"
        "优先采用网页原生摘要，没有时根据正文生成概述。"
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
    logging.info("=" * 60)
    logging.info("开始抓取日经中文网")
    logging.info("抓取入口：%s", BASE_URL)
    logging.info("不读取官方 RSS")
    logging.info("=" * 60)

    homepage = get_page(BASE_URL)

    articles = []

    if homepage:
        articles.extend(
            extract_list_articles(homepage, BASE_URL)
        )

        discovered = discover_category_pages(homepage)
    else:
        discovered = []

    # 加入已知栏目入口
    category_urls = discovered + CATEGORY_URLS

    # 栏目去重
    unique_categories = []
    seen_categories = set()

    for url in category_urls:
        url = normalize_url(url)

        if not url or url in seen_categories:
            continue

        seen_categories.add(url)
        unique_categories.append(url)

    logging.info("准备抓取栏目页面：%d个", len(unique_categories))

    for category_url in unique_categories[:MAX_CATEGORY_PAGES]:
        if len(articles) >= MAX_ITEMS * 2:
            break

        logging.info("读取栏目：%s", category_url)

        soup = get_page(category_url)

        if not soup:
            continue

        new_articles = extract_list_articles(
            soup,
            category_url
        )

        articles.extend(new_articles)

        time.sleep(0.5)

    # 新闻去重
    unique_articles = []
    seen_articles = set()

    for article in articles:
        link = article["link"]

        if link in seen_articles:
            continue

        seen_articles.add(link)
        unique_articles.append(article)

    unique_articles = unique_articles[:MAX_ITEMS]

    logging.info("新闻列表抓取完成：%d篇", len(unique_articles))

    if not unique_articles:
        raise RuntimeError(
            "没有发现新闻。请检查备用域名的 HTTP 状态和栏目页面日志。"
        )

    # 逐篇抓取文章内容
    items = []

    for index, article in enumerate(unique_articles, 1):
        logging.info(
            "处理新闻 %d/%d：%s",
            index,
            len(unique_articles),
            article["title"]
        )

        item = fetch_article(article)

        if item:
            items.append(item)

        time.sleep(0.5)

    if not items:
        raise RuntimeError("文章页面全部抓取失败，未生成 RSS。")

    write_feed(items)

    summary_count = sum(
        1 for item in items
        if item["description"] != "暂未能提取该文章的内容摘要。"
    )

    logging.info("=" * 60)
    logging.info("RSS 生成成功")
    logging.info("新闻总数：%d", len(items))
    logging.info("成功提取摘要：%d", summary_count)
    logging.info("RSS 文件：%s", OUTPUT_FILE)
    logging.info("=" * 60)


if __name__ == "__main__":
    main()
