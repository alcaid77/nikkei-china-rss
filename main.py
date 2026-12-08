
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
# 日经中文网繁体版 RSS
# 来源：https://zh.cn.nikkei.com/
# 不读取官方 RSS，直接抓取网页
# ============================================================

SITE_HOST = "zh.cn.nikkei.com"
BASE_URL = "https://zh.cn.nikkei.com/"

OUTPUT_FILE = "feed.xml"
FEED_TITLE = "日經中文網 RSS"
FEED_DESCRIPTION = "日經中文網繁體版新聞自動生成 RSS"
FEED_LINK = BASE_URL

CATEGORY_URLS = [
    ("中國經濟", "https://zh.cn.nikkei.com/china/ceconomy.html"),
    ("中國", "https://zh.cn.nikkei.com/china.html"),
    ("政治社會", "https://zh.cn.nikkei.com/politicsaeconomy/politicsasociety.html"),
    ("產業科技", "https://zh.cn.nikkei.com/industry/itelectric-appliance.html"),
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": BASE_URL,
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;"
        "q=0.9,image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "zh-TW,zh-Hant;q=0.9,zh;q=0.8,en;q=0.7",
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
session.mount("https://", adapter)
session.mount("http://", adapter)
session.headers.update(HEADERS)


# ============================================================
# URL 处理
# ============================================================

def normalize_url(url):
    if not url:
        return ""

    url = url.strip()

    if url.startswith("//"):
        url = "https:" + url

    if not url.startswith(("http://", "https://")):
        url = urljoin(BASE_URL, url)

    parsed = urlparse(url)

    # 统一使用繁体版域名
    if parsed.hostname in (
        "cn.nikkei.com",
        "zh.cn.nikkei.com"
    ):
        parsed = parsed._replace(
            scheme="https",
            netloc=SITE_HOST
        )

    return urlunparse(parsed)


def is_article_url(url):
    if not url:
        return False

    parsed = urlparse(url)

    if parsed.hostname != SITE_HOST:
        return False

    path = parsed.path.lower()

    if not path.endswith(".html"):
        return False

    if path in ("/", "/index.html"):
        return False

    filename = path.rsplit("/", 1)[-1]

    # 过滤栏目页，只保留具有数字编号的文章页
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

        response = session.get(
            url,
            timeout=30,
            allow_redirects=True
        )

        final_url = response.url

        logging.info(
            "HTTP 状态：%s | 长度：%s | 类型：%s",
            response.status_code,
            len(response.content),
            response.headers.get("Content-Type", "")
        )

        logging.info("最终地址：%s", final_url)

        # 防止繁体版请求被重定向到简体版
        final_host = urlparse(final_url).hostname

        if final_host != SITE_HOST:
            logging.warning(
                "请求被重定向到其他域名：%s",
                final_host
            )
            return None

        if response.status_code != 200:
            logging.warning(
                "网页请求失败，状态码：%s",
                response.status_code
            )
            return None

        if len(response.content) < 500:
            logging.warning("网页内容过短")
            return None

        response.encoding = response.apparent_encoding or "utf-8"

        soup = BeautifulSoup(response.text, "html.parser")

        title = (
            soup.title.get_text(" ", strip=True)
            if soup.title else ""
        )

        logging.info("网页标题：%s", title[:120])

        text = soup.get_text(" ", strip=True)
        lower_text = text.lower()

        if (
            "access denied" in lower_text
            or "captcha" in lower_text
            or "机器人" in text
            or "驗證" in text
            or "验证访问" in text
        ):
            logging.warning("疑似访问验证页面")
            return None

        return soup

    except requests.RequestException as e:
        logging.warning("网页抓取异常：%s", e)
        return None


# ============================================================
# 提取栏目新闻链接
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

    # 去重
    unique = {}
    for item in results:
        unique[item["url"]] = item

    return list(unique.values())


# ============================================================
# 文本清理
# ============================================================

def clean_text(text):
    if not text:
        return ""

    text = re.sub(r"\s+", " ", text)
    text = text.replace("\u3000", " ")

    return text.strip()


# ============================================================
# 优先获取网页原生摘要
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
            content = clean_text(tag.get("content", ""))

            if len(content) >= 15:
                return content

    # 尝试常见导语区域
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
            content = clean_text(tag.get_text(" ", strip=True))

            if len(content) >= 20:
                return content

    return ""


# ============================================================
# 没有原生摘要时，概括正文多个段落
# ============================================================

def summarize_article(soup):
    if not soup:
        return ""

    # 第一优先级：网页自己的摘要
    native = get_native_summary(soup)

    if native:
        return native[:500]

    # 第二优先级：从正文多个段落概括
    selectors = [
        "article",
        ".article-body",
        ".article-content",
        ".articleMain",
        "#articleBody",
        ".content",
        "main",
    ]

    for selector in selectors:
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
            summary = " ".join(paragraphs[:4])
            return summary[:500]

    # 最后尝试提取页面较长段落
    paragraphs = []

    for p in soup.select("p"):
        text = clean_text(p.get_text(" ", strip=True))

        if len(text) >= 35:
            paragraphs.append(text)

    if paragraphs:
        return " ".join(paragraphs[:3])[:500]

    return ""


# ============================================================
# 获取文章发布时间
# ============================================================

def get_pub_date(soup):
    selectors = [
        'meta[property="article:published_time"]',
        'meta[name="pubdate"]',
        'meta[name="date"]',
        "time[datetime]",
    ]

    for selector in selectors:
        tag = soup.select_one(selector)

        if not tag:
            continue

        value = (
            tag.get("content")
            or tag.get("datetime")
            or tag.get_text(" ", strip=True)
        )

        if not value:
            continue

        try:
            parsed = datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )

            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)

            return parsed.astimezone(timezone.utc)

        except (ValueError, TypeError):
            continue

    return datetime.now(timezone.utc)


# ============================================================
# 抓取单篇文章
# ============================================================

def parse_article(item, category):
    soup = get_page(item["url"])

    if not soup:
        return None

    title = clean_text(item.get("title", ""))

    if not title and soup.title:
        title = clean_text(soup.title.get_text(" ", strip=True))

    if not title:
        return None

    summary = summarize_article(soup)

    if not summary:
        summary = title

    return {
        "title": title,
        "url": item["url"],
        "summary": summary,
        "category": category,
        "pub_date": get_pub_date(soup),
    }


# ============================================================
# 生成 RSS
# ============================================================

def write_feed(items):
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")

    ET.SubElement(channel, "title").text = FEED_TITLE
    ET.SubElement(channel, "link").text = FEED_LINK
    ET.SubElement(channel, "description").text = FEED_DESCRIPTION
    ET.SubElement(channel, "language").text = "zh-tw"

    ET.SubElement(channel, "lastBuildDate").text = formatdate(
        time.time(),
        usegmt=True
    )

    for item in items:
        node = ET.SubElement(channel, "item")

        ET.SubElement(node, "title").text = item["title"]
        ET.SubElement(node, "link").text = item["url"]

        ET.SubElement(
            node,
            "guid",
            isPermaLink="true"
        ).text = item["url"]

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
    logging.info("開始抓取日經中文網繁體版")
    logging.info("網站：%s", BASE_URL)
    logging.info("不讀取官方 RSS")
    logging.info("=" * 60)

    all_links = []
    seen_urls = set()

    # 先测试繁体版首页
    logging.info("测试繁体版首页")

    homepage = get_page(BASE_URL)

    if homepage:
        links = extract_article_links(homepage)

        logging.info("首页找到新闻链接：%s", len(links))

        for item in links:
            if item["url"] not in seen_urls:
                seen_urls.add(item["url"])
                all_links.append(("首頁", item))
    else:
        logging.warning("繁体版首页无法正常读取")

    # 抓取新闻栏目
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

    # 抓取文章
    articles = []
    seen_article_urls = set()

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

        if article["url"] in seen_article_urls:
            continue

        seen_article_urls.add(article["url"])
        articles.append(article)

        time.sleep(0.3)

    # 按发布时间倒序
    articles.sort(
        key=lambda x: x["pub_date"],
        reverse=True
    )

    articles = articles[:50]

    if not articles:
        raise RuntimeError(
            "繁体版没有抓取到有效新闻。"
            "请检查日志中的 HTTP 状态、最终地址和网页标题。"
        )

    write_feed(articles)

    logging.info("=" * 60)
    logging.info("抓取完成")
    logging.info("最终 RSS 新闻数量：%s", len(articles))
    logging.info("=" * 60)


if __name__ == "__main__":
    main()
