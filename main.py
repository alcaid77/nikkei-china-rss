
import re
import time
import logging
import requests
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, urlunparse
from email.utils import formatdate
from datetime import datetime, timezone
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


# ============================================================
# 日经中文网 RSS
# 不访问官方 RSS
# 使用备用 ELB 域名的 HTTP + 原站 Host
# ============================================================

SITE_HOST = "elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com"
BASE_URL = f"http://{SITE_HOST}/"
ORIGINAL_HOST = "cn.nikkei.com"

OUTPUT_FILE = "feed.xml"
FEED_TITLE = "日经中文网 RSS"
FEED_DESCRIPTION = "日经中文网新闻栏目自动生成 RSS"
FEED_LINK = "https://cn.nikkei.com/"

CATEGORY_URLS = [
    ("中国经济", "http://elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com/china/ceconomy.html"),
    ("中国", "http://elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com/china.html"),
    ("政治社会", "http://elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com/politicsaeconomy/politicsasociety.html"),
    ("产业科技", "http://elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com/industry/itelectric-appliance.html"),
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Host": ORIGINAL_HOST,
    "Referer": "https://cn.nikkei.com/",
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;"
        "q=0.9,image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Connection": "keep-alive",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)


# ============================================================
# HTTP 会话
# ============================================================

session = requests.Session()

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
session.headers.update(HEADERS)


# ============================================================
# URL 处理
# ============================================================

def normalize_url(url):
    if not url:
        return ""

    url = url.strip()

    if url.startswith("//"):
        url = "http:" + url

    if not url.startswith(("http://", "https://")):
        url = urljoin(BASE_URL, url)

    parsed = urlparse(url)

    # 将原站链接统一改为备用 ELB 的 HTTP 地址
    if parsed.hostname in (ORIGINAL_HOST, SITE_HOST):
        parsed = parsed._replace(
            scheme="http",
            netloc=SITE_HOST
        )

    return urlunparse(parsed)


def is_article_url(url):
    if not url:
        return False

    parsed = urlparse(url)
    path = parsed.path.lower()

    if not path.endswith(".html"):
        return False

    # 排除首页及明显的栏目入口
    if path in ("/", "/index.html"):
        return False

    # 日经文章链接通常包含数字编号
    filename = path.rsplit("/", 1)[-1]

    if not re.search(r"\d{4,}", filename):
        return False

    return True


# ============================================================
# 网页抓取
# ============================================================

def get_page(url):
    url = normalize_url(url)

    try:
        logging.info("请求网页：%s", url)

        # 不自动跟随跳转，避免自定义 Host 被带到其他域名
        response = session.get(
            url,
            timeout=25,
            allow_redirects=False
        )

        logging.info(
            "HTTP 状态：%s | 长度：%s | 类型：%s",
            response.status_code,
            len(response.content),
            response.headers.get("Content-Type", "")
        )

        if response.is_redirect or response.is_permanent_redirect:
            logging.warning(
                "服务器返回跳转：%s",
                response.headers.get("Location", "")
            )
            return None

        if response.status_code != 200:
            logging.warning("网页请求失败，状态码：%s", response.status_code)
            return None

        if len(response.content) < 500:
            logging.warning("网页内容过短，可能不是正常新闻页面")
            return None

        response.encoding = response.apparent_encoding or "utf-8"

        soup = BeautifulSoup(response.text, "html.parser")

        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        logging.info("网页标题：%s", title[:100])

        # 检查是否返回验证页
        text = soup.get_text(" ", strip=True)
        check_text = text.lower()

        if (
            "access denied" in check_text
            or "captcha" in check_text
            or "机器人" in text
            or "验证访问" in text
        ):
            logging.warning("疑似访问验证页面，不作为新闻页面处理")
            return None

        return soup

    except requests.RequestException as e:
        logging.warning("网页抓取异常：%s", e)
        return None


# ============================================================
# 从栏目页提取新闻链接
# ============================================================

def extract_article_links(soup):
    results = []

    if not soup:
        return results

    for a in soup.select("a[href]"):
        href = a.get("href", "").strip()
        title = a.get_text(" ", strip=True)

        if not href or not title:
            continue

        url = normalize_url(href)

        if not is_article_url(url):
            continue

        if len(title) < 5:
            continue

        results.append({
            "title": title,
            "url": url
        })

    return results


# ============================================================
# 获取网页原生摘要
# ============================================================

def get_native_summary(soup):
    if not soup:
        return ""

    selectors = [
        'meta[property="og:description"]',
        'meta[name="description"]',
        'meta[name="Description"]',
        'meta[property="twitter:description"]',
        'meta[name="twitter:description"]',
    ]

    for selector in selectors:
        tag = soup.select_one(selector)

        if tag:
            content = tag.get("content", "").strip()

            if content and len(content) >= 15:
                return clean_text(content)

    # 尝试网页中常见的导语区域
    selectors = [
        ".article-lead",
        ".article-summary",
        ".lead",
        ".summary",
        ".article-intro",
        ".article__lead",
        ".news-lead",
    ]

    for selector in selectors:
        tag = soup.select_one(selector)

        if tag:
            content = tag.get_text(" ", strip=True)

            if content and len(content) >= 20:
                return clean_text(content)

    return ""


# ============================================================
# 从正文概括摘要
# ============================================================

def clean_text(text):
    if not text:
        return ""

    text = re.sub(r"\s+", " ", text)
    text = text.replace("\u3000", " ")
    return text.strip()


def summarize_article(soup):
    if not soup:
        return ""

    # 优先网页原生摘要
    native = get_native_summary(soup)

    if native:
        return native[:500]

    # 没有原生摘要时，从正文多个段落概括
    for selector in [
        "article",
        ".article-body",
        ".article-content",
        ".articleMain",
        "#articleBody",
        ".content",
        "main",
    ]:
        container = soup.select_one(selector)

        if not container:
            continue

        for tag in container.select(
            "script, style, nav, footer, header, aside, "
            ".related, .recommend, .share, .breadcrumb"
        ):
            tag.decompose()

        paragraphs = []

        for p in container.select("p"):
            text = clean_text(p.get_text(" ", strip=True))

            if len(text) >= 25:
                paragraphs.append(text)

        if paragraphs:
            # 组合多个正文段落，形成内容概述，而非直接截取单句
            summary = " ".join(paragraphs[:4])
            return summary[:500]

    # 最后尝试页面中所有较长段落
    paragraphs = []

    for p in soup.select("p"):
        text = clean_text(p.get_text(" ", strip=True))

        if len(text) >= 35:
            paragraphs.append(text)

    if paragraphs:
        return " ".join(paragraphs[:3])[:500]

    return ""


# ============================================================
# 获取文章信息
# ============================================================

def parse_article(item, category):
    url = item["url"]

    soup = get_page(url)

    if not soup:
        return None

    # 文章标题优先使用栏目页标题，再尝试文章页标题
    title = item.get("title", "").strip()

    if not title and soup.title:
        title = soup.title.get_text(" ", strip=True)

    if not title:
        return None

    summary = summarize_article(soup)

    if not summary:
        summary = title

    # 发布时间
    pub_date = None

    date_selectors = [
        "meta[property='article:published_time']",
        "meta[name='pubdate']",
        "meta[name='date']",
        "time[datetime]",
    ]

    for selector in date_selectors:
        tag = soup.select_one(selector)

        if not tag:
            continue

        date_value = (
            tag.get("content")
            or tag.get("datetime")
            or tag.get_text(" ", strip=True)
        )

        if date_value:
            try:
                parsed = datetime.fromisoformat(
                    date_value.replace("Z", "+00:00")
                )

                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)

                pub_date = parsed.astimezone(timezone.utc)
                break
            except (ValueError, TypeError):
                pass

    if pub_date is None:
        pub_date = datetime.now(timezone.utc)

    return {
        "title": title,
        "url": url,
        "summary": summary,
        "category": category,
        "pub_date": pub_date,
    }


# ============================================================
# RSS 输出
# ============================================================

def write_feed(items):
    rss = ET.Element("rss", version="2.0")

    channel = ET.SubElement(rss, "channel")

    ET.SubElement(channel, "title").text = FEED_TITLE
    ET.SubElement(channel, "link").text = FEED_LINK
    ET.SubElement(channel, "description").text = FEED_DESCRIPTION
    ET.SubElement(channel, "language").text = "zh-cn"
    ET.SubElement(channel, "lastBuildDate").text = formatdate(
        time.time(), usegmt=True
    )

    for item in items:
        node = ET.SubElement(channel, "item")

        ET.SubElement(node, "title").text = item["title"]
        ET.SubElement(node, "link").text = item["url"]
        ET.SubElement(node, "guid", isPermaLink="true").text = item["url"]
        ET.SubElement(node, "description").text = item["summary"]
        ET.SubElement(node, "category").text = item["category"]
        ET.SubElement(node, "pubDate").text = formatdate(
            item["pub_date"].timestamp(),
            usegmt=True
        )

    tree = ET.ElementTree(rss)

    try:
        ET.indent(tree, space="  ")
    except AttributeError:
        pass

    tree.write(
        OUTPUT_FILE,
        encoding="utf-8",
        xml_declaration=True
    )

    logging.info("RSS 文件已生成：%s", OUTPUT_FILE)
    logging.info("RSS 新闻数量：%s", len(items))


# ============================================================
# 主程序
# ============================================================

def main():
    logging.info("=" * 60)
    logging.info("开始抓取日经中文网")
    logging.info("不读取官方 RSS")
    logging.info("备用域名：%s", SITE_HOST)
    logging.info("访问方式：HTTP + Host: %s", ORIGINAL_HOST)
    logging.info("=" * 60)

    all_links = []
    seen_urls = set()

    # 先测试备用域名首页
    logging.info("测试备用域名首页")
    homepage = get_page(BASE_URL)

    if homepage:
        homepage_links = extract_article_links(homepage)

        for item in homepage_links:
            if item["url"] not in seen_urls:
                seen_urls.add(item["url"])
                all_links.append(("首页", item))

        logging.info("首页找到新闻：%s", len(homepage_links))
    else:
        logging.warning("备用域名首页未能正常读取")

    # 抓取各新闻栏目
    for category, category_url in CATEGORY_URLS:
        logging.info("-" * 50)
        logging.info("抓取栏目：%s", category)
        logging.info("栏目地址：%s", category_url)

        soup = get_page(category_url)

        if not soup:
            logging.warning("栏目抓取失败：%s", category)
            continue

        links = extract_article_links(soup)
        logging.info("栏目找到新闻链接：%s", len(links))

        for item in links:
            if item["url"] in seen_urls:
                continue

            seen_urls.add(item["url"])
            all_links.append((category, item))

    logging.info("=" * 60)
    logging.info("共发现新闻链接：%s", len(all_links))

    # 抓取文章正文和摘要
    articles = []
    seen_titles = set()

    for index, (category, item) in enumerate(all_links[:60], 1):
        logging.info(
            "处理文章 %s/%s：%s",
            index,
            min(len(all_links), 60),
            item["title"]
        )

        article = parse_article(item, category)

        if not article:
            continue

        if article["url"] in seen_titles:
            continue

        seen_titles.add(article["url"])
        articles.append(article)

        time.sleep(0.3)

    # 按时间倒序
    articles.sort(
        key=lambda x: x["pub_date"],
        reverse=True
    )

    articles = articles[:50]

    if not articles:
        raise RuntimeError(
            "没有抓取到有效新闻。请查看日志中的 HTTP 状态、跳转地址和网页标题。"
        )

    write_feed(articles)

    logging.info("=" * 60)
    logging.info("抓取完成")
    logging.info("最终 RSS 新闻数量：%s", len(articles))
    logging.info("=" * 60)


if __name__ == "__main__":
    main()
