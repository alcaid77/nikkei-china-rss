
import logging
import re
import html
import requests
import feedparser
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse
from email.utils import formatdate
from datetime import datetime, timezone
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

RSS_URLS = [
    "http://cn.nikkei.com/rss.html",
    "https://cn.nikkei.com/rss.html",
]

OUTPUT_FILE = "feed.xml"
MAX_ITEMS = 50

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;"
        "q=0.9,*/*;q=0.8"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://cn.nikkei.com/",
}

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
session.mount("http://", adapter)
session.mount("https://", adapter)


def clean_text(value):
    if not value:
        return ""
    value = html.unescape(str(value))
    value = BeautifulSoup(value, "html.parser").get_text(" ", strip=True)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def valid_article_url(url):
    if not url:
        return False
    parsed = urlparse(url)
    return (
        parsed.scheme in ("http", "https")
        and parsed.netloc.lower() in (
            "cn.nikkei.com",
            "www.cn.nikkei.com"
        )
        and parsed.path.endswith(".html")
        and "/rss.html" not in parsed.path
    )


def get_feed_description(entry):
    """尽可能读取官方 RSS 中已有的摘要字段。"""
    candidates = []

    for key in ("summary", "description", "subtitle"):
        value = entry.get(key)
        if value:
            candidates.append(value)

    summary_detail = entry.get("summary_detail")
    if isinstance(summary_detail, dict):
        candidates.append(summary_detail.get("value", ""))

    for content in entry.get("content", []) or []:
        if isinstance(content, dict):
            candidates.append(content.get("value", ""))

    for value in candidates:
        text = clean_text(value)
        if len(text) >= 25:
            return text

    return ""


def extract_native_summary(soup):
    """优先提取网页原生摘要、导语和 SEO 描述。"""

    meta_names = [
        ("property", "og:description"),
        ("name", "description"),
        ("name", "twitter:description"),
        ("property", "twitter:description"),
    ]

    for attr, name in meta_names:
        tag = soup.find("meta", attrs={attr: name})
        if tag and tag.get("content"):
            text = clean_text(tag["content"])
            if len(text) >= 25:
                return text

    selectors = [
        ".article-intro",
        ".article-summary",
        ".article-lead",
        ".article_lead",
        ".intro",
        ".summary",
        ".lead",
        ".description",
        ".itemIntro",
        ".item-intro",
        ".articleHeader",
        ".article-header",
        ".article-info",
        ".item-page p",
        "article .lead",
        "article .intro",
    ]

    for selector in selectors:
        for node in soup.select(selector):
            text = clean_text(node.get_text(" ", strip=True))
            if 30 <= len(text) <= 1200:
                return text

    return ""


def extract_article_paragraphs(soup):
    """从正文区域提取有实际内容的段落。"""

    selectors = [
        "#articleBody",
        "#article-body",
        ".articleBody",
        ".article-body",
        ".item-page",
        ".article-content",
        ".article_content",
        ".content-text",
        ".articleText",
        "article",
        "main",
    ]

    containers = []
    for selector in selectors:
        containers.extend(soup.select(selector))

    # 优先使用找到的正文容器；没有时再从整个页面提取
    for container in containers:
        paragraphs = []
        for p in container.find_all(["p", "div"], recursive=True):
            text = clean_text(p.get_text(" ", strip=True))
            if len(text) >= 35:
                if not any(text == old for old in paragraphs):
                    paragraphs.append(text)

        if len(paragraphs) >= 2:
            return paragraphs

    paragraphs = []
    for p in soup.find_all("p"):
        text = clean_text(p.get_text(" ", strip=True))
        if len(text) >= 45 and text not in paragraphs:
            paragraphs.append(text)

    return paragraphs


def summarize_paragraphs(paragraphs):
    """
    没有网页原生摘要时，根据正文不同位置的内容
    组合成简短概述，避免只截取正文第一句话。
    """
    if not paragraphs:
        return ""

    # 排除明显的版权、导航、广告和无关内容
    useful = []
    for p in paragraphs:
        if len(p) < 35:
            continue
        if any(x in p for x in [
            "版权声明", "相关阅读", "责任编辑",
            "分享到", "广告", "登录后",
            "订阅电子报", "日经中文网微信"
        ]):
            continue
        useful.append(p)

    if not useful:
        useful = paragraphs

    # 选取开头、主体中段和后段，尽量覆盖全文不同信息
    if len(useful) <= 3:
        selected = useful
    else:
        selected = [
            useful[0],
            useful[len(useful) // 2],
            useful[-1]
        ]

    result = " ".join(selected)
    result = re.sub(r"\s+", " ", result).strip()

    if len(result) > 450:
        result = result[:447].rstrip("，。；、 ") + "……"

    return result


def fetch_article_summary(url):
    try:
        response = session.get(url, timeout=(15, 30))
        logging.info(
            "文章页面状态：%s | %s | %s字",
            response.status_code,
            response.url,
            len(response.text)
        )
        response.raise_for_status()

        soup = BeautifulSoup(response.content, "html.parser")

        # 第一优先级：网页自己的摘要或导语
        native = extract_native_summary(soup)
        if native:
            logging.info("成功提取网页原生摘要：%s", native[:80])
            return native

        # 第二优先级：根据正文多个段落概括
        paragraphs = extract_article_paragraphs(soup)
        summary = summarize_paragraphs(paragraphs)

        if summary:
            logging.info(
                "从正文生成摘要：提取%d个段落，摘要长度%d",
                len(paragraphs),
                len(summary)
            )
            return summary

        logging.warning("文章页面没有找到可用摘要或正文：%s", url)

    except Exception as e:
        logging.warning("文章摘要抓取失败：%s | %s", url, e)

    return ""


def fetch_rss():
    for rss_url in RSS_URLS:
        try:
            logging.info("尝试读取官方 RSS：%s", rss_url)
            response = session.get(rss_url, timeout=(15, 30))

            logging.info(
                "RSS 状态：%s，内容长度：%d，类型：%s",
                response.status_code,
                len(response.content),
                response.headers.get("Content-Type", "")
            )

            response.raise_for_status()
            parsed = feedparser.parse(response.content)

            logging.info(
                "RSS 解析结果：条目%d，bozo=%s",
                len(parsed.entries),
                parsed.get("bozo", False)
            )

            if parsed.entries:
                return parsed.entries

        except Exception as e:
            logging.warning("官方 RSS 读取失败：%s", e)

    return []


def make_item(title, link, description, pubdate=None):
    title = clean_text(title)
    description = clean_text(description)

    if not title or not link:
        return None

    if not description:
        description = "该文章暂未能提取到摘要。"

    if pubdate:
        try:
            date_value = formatdate(
                int(pubdate),
                usegmt=True
            )
        except Exception:
            date_value = formatdate(usegmt=True)
    else:
        date_value = formatdate(usegmt=True)

    return {
        "title": title,
        "link": link,
        "description": description,
        "pubDate": date_value,
    }


def main():
    logging.info("开始抓取日经中文网")

    entries = fetch_rss()
    items = []
    seen = set()

    logging.info("官方 RSS 返回新闻：%d篇", len(entries))

    for entry in entries[:MAX_ITEMS]:
        title = clean_text(entry.get("title", ""))
        link = urljoin(
            "https://cn.nikkei.com/",
            entry.get("link", "")
        )

        if not valid_article_url(link) or link in seen:
            continue

        seen.add(link)

        # 先使用官方 RSS 的摘要
        summary = get_feed_description(entry)

        # RSS 没有摘要时，访问文章页补充
        if not summary:
            logging.info("RSS没有摘要，抓取文章页面：%s", title)
            summary = fetch_article_summary(link)

        pubdate = entry.get("published_parsed")
        timestamp = None
        if pubdate:
            try:
                from calendar import timegm
                timestamp = timegm(pubdate)
            except Exception:
                pass

        item = make_item(title, link, summary, timestamp)
        if item:
            items.append(item)
            logging.info(
                "新闻已加入：%s | 摘要%d字",
                title,
                len(item["description"])
            )

    if not items:
        raise RuntimeError("没有抓取到新闻，未生成空 RSS。")

    # 生成 RSS 2.0
    from xml.etree.ElementTree import (
        Element, SubElement, ElementTree
    )

    rss = Element("rss", {"version": "2.0"})
    channel = SubElement(rss, "channel")

    SubElement(channel, "title").text = "日经中文网"
    SubElement(channel, "link").text = "https://cn.nikkei.com/"
    SubElement(channel, "description").text = (
        "日经中文网新闻 RSS，优先采用网页原生摘要，"
        "没有原生摘要时根据文章正文生成概述。"
    )
    SubElement(channel, "language").text = "zh-cn"
    SubElement(channel, "lastBuildDate").text = formatdate(usegmt=True)

    for data in items:
        node = SubElement(channel, "item")
        SubElement(node, "title").text = data["title"]
        SubElement(node, "link").text = data["link"]
        SubElement(node, "guid", {"isPermaLink": "true"}).text = data["link"]
        SubElement(node, "description").text = data["description"]
        SubElement(node, "pubDate").text = data["pubDate"]

    ElementTree(rss).write(
        OUTPUT_FILE,
        encoding="utf-8",
        xml_declaration=True
    )

    logging.info(
        "RSS生成完成：%d篇新闻，其中有摘要：%d篇",
        len(items),
        sum(
            1 for item in items
            if item["description"] != "该文章暂未能提取到摘要。"
        )
    )


if __name__ == "__main__":
    main()
