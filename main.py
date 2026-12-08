
import re
import logging
import requests
import feedparser
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse
from datetime import datetime, timezone
from email.utils import format_datetime
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

BASES = [
    "https://cn.nikkei.com/",
    "http://cn.nikkei.com/"
]

RSS_URLS = [
    "https://cn.nikkei.com/rss.html",
    "http://cn.nikkei.com/rss.html"
]

OUTPUT = "feed.xml"
articles = {}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "application/rss+xml, application/xml, "
        "text/xml, text/html, */*"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9"
}

session = requests.Session()
session.headers.update(HEADERS)

retry = Retry(
    total=3,
    connect=3,
    read=2,
    backoff_factor=1,
    status_forcelist=[429, 500, 502, 503, 504],
    allowed_methods=["GET"]
)

adapter = HTTPAdapter(max_retries=retry)
session.mount("https://", adapter)
session.mount("http://", adapter)


def request_url(url):
    try:
        response = session.get(
            url,
            timeout=(15, 30),
            allow_redirects=True
        )

        logging.info(
            "请求 %s | 状态码 %s | 最终地址 %s | 长度 %d",
            url,
            response.status_code,
            response.url,
            len(response.content)
        )

        response.raise_for_status()
        return response

    except Exception as e:
        logging.warning("请求失败 %s: %s", url, repr(e))
        return None


def clean(value):
    if not value:
        return ""

    soup = BeautifulSoup(str(value), "html.parser")
    return re.sub(
        r"\s+", " ", soup.get_text(" ", strip=True)
    ).strip()


def valid_url(url):
    p = urlparse(url)

    if p.hostname not in [
        "cn.nikkei.com",
        "www.cn.nikkei.com"
    ]:
        return False

    if not p.path.lower().endswith(".html"):
        return False

    if any(x in p.path.lower() for x in [
        "/component/",
        "/search",
        "/login",
        "/rss"
    ]):
        return False

    return True


def add_article(title, link, summary="", published=None):
    title = clean(title)

    if not title or not link:
        return

    link = urljoin("https://cn.nikkei.com/", link)

    if not valid_url(link):
        return

    if link in articles:
        if len(summary) > len(articles[link]["summary"]):
            articles[link]["summary"] = summary
        return

    articles[link] = {
        "title": title,
        "link": link,
        "summary": clean(summary),
        "published": published or datetime.now(timezone.utc)
    }


def collect_rss():
    logging.info("=" * 50)
    logging.info("开始读取官方 RSS")
    logging.info("=" * 50)

    for url in RSS_URLS:
        response = request_url(url)

        if response is None:
            continue

        content = response.content

        logging.info(
            "RSS 内容类型：%s",
            response.headers.get("Content-Type", "")
        )

        if not content:
            continue

        feed = feedparser.parse(content)

        logging.info(
            "RSS 解析状态：bozo=%s，条目数=%d",
            feed.bozo,
            len(feed.entries)
        )

        if feed.bozo:
            logging.warning(
                "RSS 解析提示：%s",
                feed.bozo_exception
            )

        if not feed.entries:
            logging.warning(
                "没有解析到条目，响应开头：%s",
                content[:300]
            )
            continue

        for entry in feed.entries:
            title = entry.get("title", "")
            link = entry.get("link", "")

            summary = (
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

            add_article(
                title,
                link,
                summary,
                published
            )

        if articles:
            logging.info(
                "官方 RSS 成功获得 %d 篇新闻",
                len(articles)
            )
            return True

    logging.warning("所有官方 RSS 地址均未获得有效新闻")
    return False


def collect_homepage():
    logging.info("开始抓取网站首页")

    for base in BASES:
        response = request_url(base)

        if response is None:
            continue

        soup = BeautifulSoup(
            response.content,
            "html.parser"
        )

        links = {}

        for a in soup.select("a[href]"):
            url = urljoin(base, a.get("href", ""))
            title = clean(a.get_text(" ", strip=True))

            if valid_url(url) and title:
                links[url] = title

        logging.info(
            "首页 %s 找到 %d 个新闻链接",
            base,
            len(links)
        )

        for url, title in links.items():
            add_article(title, url)

        if links:
            return True

    logging.warning("首页所有地址均无法获取有效文章")
    return False


def collect_category():
    logging.info("开始补充新闻栏目")

    categories = [
        "https://cn.nikkei.com/news.html",
        "https://cn.nikkei.com/china.html",
        "https://cn.nikkei.com/industry.html",
        "https://cn.nikkei.com/economy.html",
        "https://cn.nikkei.com/politicsaeconomy.html"
    ]

    for url in categories:
        response = request_url(url)

        if response is None:
            continue

        soup = BeautifulSoup(
            response.content,
            "html.parser"
        )

        count = 0

        for a in soup.select("a[href]"):
            link = urljoin(url, a.get("href", ""))
            title = clean(a.get_text(" ", strip=True))

            if valid_url(link) and title:
                before = len(articles)
                add_article(title, link)

                if len(articles) > before:
                    count += 1

        logging.info(
            "栏目 %s 新增 %d 篇",
            url,
            count
        )


def native_summary(soup):
    selectors = [
        'meta[property="og:description"]',
        'meta[name="description"]',
        'meta[name="twitter:description"]',
        ".article-intro",
        ".article-summary",
        ".intro",
        ".summary"
    ]

    for selector in selectors:
        tag = soup.select_one(selector)

        if not tag:
            continue

        if tag.name == "meta":
            value = clean(tag.get("content", ""))
        else:
            value = clean(tag.get_text(" ", strip=True))

        if len(value) >= 25:
            return value

    return ""


def generated_summary(soup):
    selectors = [
        "#article-content",
        ".article-content",
        ".articleBody",
        ".article-body",
        "article",
        "main"
    ]

    container = None

    for selector in selectors:
        node = soup.select_one(selector)

        if node and len(node.get_text(strip=True)) > 150:
            container = node
            break

    if container is None:
        container = soup.body or soup

    paragraphs = []

    for p in container.select("p"):
        value = clean(p.get_text(" ", strip=True))

        if len(value) < 25:
            continue

        if any(x in value for x in [
            "版权声明",
            "责任编辑",
            "相关阅读",
            "分享到",
            "上一篇",
            "下一篇"
        ]):
            continue

        paragraphs.append(value)

    if not paragraphs:
        return ""

    selected = [paragraphs[0]]

    if len(paragraphs) >= 3:
        middle = paragraphs[len(paragraphs) // 2]
        if middle not in selected:
            selected.append(middle)

    if len(paragraphs) >= 2:
        last = paragraphs[-1]
        if last not in selected:
            selected.append(last)

    result = " ".join(selected)

    if len(result) > 450:
        result = result[:450].rsplit("。", 1)[0] + "。"

    return result


def article_date(soup):
    for selector in [
        'meta[property="article:published_time"]',
        'meta[name="publishdate"]',
        'meta[name="date"]',
        "time"
    ]:
        tag = soup.select_one(selector)

        if not tag:
            continue

        value = (
            tag.get("content")
            or tag.get("datetime")
            or tag.get_text(" ", strip=True)
        )

        try:
            return datetime.fromisoformat(
                value.replace("Z", "+00:00")
            ).astimezone(timezone.utc)
        except Exception:
            pass

    return datetime.now(timezone.utc)


def complete_articles():
    logging.info("开始补充文章摘要")

    items = list(articles.values())[:100]

    for i, item in enumerate(items, 1):
        if len(item["summary"]) >= 40:
            continue

        response = request_url(item["link"])

        if response is None:
            continue

        soup = BeautifulSoup(
            response.content,
            "html.parser"
        )

        # 优先使用网页自己的摘要。
        summary = native_summary(soup)

        # 没有原生摘要才概括正文。
        if not summary:
            summary = generated_summary(soup)

        if summary:
            item["summary"] = summary

        item["published"] = article_date(soup)

        logging.info(
            "摘要处理 %d/%d：%s",
            i,
            len(items),
            item["title"]
        )


def write_feed():
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")

    ET.SubElement(channel, "title").text = "日经中文网 RSS"
    ET.SubElement(channel, "link").text = "https://cn.nikkei.com/"
    ET.SubElement(channel, "description").text = (
        "日经中文网新闻及经济、产业、国际报道"
    )
    ET.SubElement(channel, "language").text = "zh-cn"

    items = sorted(
        articles.values(),
        key=lambda x: x["published"],
        reverse=True
    )

    for data in items[:100]:
        item = ET.SubElement(channel, "item")

        ET.SubElement(item, "title").text = data["title"]
        ET.SubElement(item, "link").text = data["link"]

        ET.SubElement(
            item,
            "guid",
            isPermaLink="true"
        ).text = data["link"]

        ET.SubElement(
            item,
            "description"
        ).text = data["summary"] or data["title"]

        ET.SubElement(
            item,
            "pubDate"
        ).text = format_datetime(data["published"])

    ET.indent(root, space="  ")

    ET.ElementTree(root).write(
        OUTPUT,
        encoding="utf-8",
        xml_declaration=True
    )

    logging.info("RSS 已生成：%d 篇", len(items))


def main():
    logging.info("=" * 55)
    logging.info("开始抓取日经中文网")
    logging.info("=" * 55)

    collect_rss()

    # 官方 RSS 有内容时不依赖首页。
    if len(articles) < 10:
        collect_homepage()
        collect_category()

    if not articles:
        raise RuntimeError(
            "没有抓取到新闻，请查看上方 HTTP 状态码、"
            "响应内容和 RSS 解析日志。"
        )

    complete_articles()
    write_feed()

    logging.info(
        "任务完成，共 %d 篇新闻",
        len(articles)
    )


if __name__ == "__main__":
    main()
