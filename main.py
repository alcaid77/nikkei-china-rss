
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
# 新方案：栏目 dt a + 文章 print=1
# ============================================================

BASE_URLS = [
    "https://zh.cn.nikkei.com",
    "https://cn.nikkei.com",
]

CATEGORY_PATH = "/china.html"
FEED_FILE = "feed.xml"

MAX_ITEMS = 30
MAX_PAGES = 3
RETRY_TIMES = 3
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
    "Referer": "https://zh.cn.nikkei.com/",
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


def get_soup(url):
    for attempt in range(1, RETRY_TIMES + 1):
        try:
            response = session.get(
                url,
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
                if response.status_code == 202:
                    logging.warning("HTTP 202，尝试重新请求")

                time.sleep(3 * attempt)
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
                logging.warning("页面内容过短")
                continue

            title = (
                soup.title.get_text(strip=True)
                if soup.title else ""
            )

            if any(x in (title + text[:1000]).lower()
                   for x in [
                       "access denied",
                       "request blocked",
                       "captcha",
                       "verify you are human"
                   ]):
                logging.warning("检测到拦截页面")
                continue

            return soup

        except requests.RequestException as e:
            logging.warning("请求失败：%s", e)

        time.sleep(3 * attempt)

    return None


def article_url_valid(url):
    parsed = urlparse(url)

    if parsed.netloc.lower() not in (
        "zh.cn.nikkei.com",
        "cn.nikkei.com"
    ):
        return False

    path = parsed.path.lower()

    if not path.startswith("/china/"):
        return False

    if not path.endswith(".html"):
        return False

    filename = path.split("/")[-1]

    if not re.search(r"\d{4,}", filename):
        return False

    return True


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


def article_date_from_url(url):
    match = re.search(
        r"/\d+-(20\d{2}-\d{2}-\d{2})",
        url
    )

    if match:
        return extract_date(match.group(1))

    return None


# ============================================================
# 中国栏目新闻列表
# ============================================================

def extract_category_items(soup, current_url):
    results = []
    seen = set()

    # 第一优先级：日经栏目新闻列表的 dt a
    anchors = soup.select("dt a[href]")

    logging.info(
        "栏目 dt a 找到 %s 个链接",
        len(anchors)
    )

    # 备用：页面其他链接
    if not anchors:
        logging.warning(
            "没有找到 dt a，改用页面全部链接"
        )
        anchors = soup.find_all("a", href=True)

    for anchor in anchors:
        url = urljoin(
            current_url,
            anchor.get("href", "")
        )

        url = url.split("#")[0]

        if not article_url_valid(url):
            continue

        title = clean_text(
            anchor.get_text(" ", strip=True)
        )

        if len(title) < 5:
            continue

        if url in seen:
            continue

        seen.add(url)

        results.append({
            "title": title,
            "link": url,
            "published": article_date_from_url(url),
        })

    return results


# ============================================================
# 栏目分页
# ============================================================

def get_category_pages(base_url):
    return [
        base_url + CATEGORY_PATH,
        base_url + CATEGORY_PATH + "?start=20",
        base_url + CATEGORY_PATH + "?start=40",
    ]


def fetch_category():
    for base_url in BASE_URLS:
        logging.info("=" * 55)
        logging.info("尝试栏目入口：%s", base_url)

        # 先建立会话
        homepage = get_soup(base_url + "/")

        if homepage is None:
            logging.warning("首页访问失败，继续备用域名")
            continue

        all_items = []
        seen = set()

        for page, url in enumerate(
            get_category_pages(base_url),
            1
        ):
            logging.info(
                "抓取中国栏目第 %s 页：%s",
                page,
                url
            )

            soup = get_soup(url)

            if soup is None:
                logging.warning("栏目页面无法访问")
                if page == 1:
                    break
                continue

            items = extract_category_items(
                soup,
                url
            )

            logging.info(
                "本页识别到 %s 篇文章",
                len(items)
            )

            new_count = 0

            for item in items:
                if item["link"] in seen:
                    continue

                seen.add(item["link"])
                all_items.append(item)
                new_count += 1

            logging.info("新增新闻：%s", new_count)

            if len(all_items) >= MAX_ITEMS:
                break

            if not items:
                break

            time.sleep(2)

        if all_items:
            logging.info(
                "成功获取 %s 篇中国栏目新闻",
                len(all_items)
            )
            return all_items[:MAX_ITEMS]

        logging.warning(
            "%s 没有获取到新闻，尝试下一个入口",
            base_url
        )

    raise RuntimeError(
        "所有日经中文网入口均无法取得中国栏目新闻"
    )


# ============================================================
# 原生摘要
# ============================================================

def extract_native_summary(soup):
    selectors = [
        ("property", "og:description"),
        ("name", "description"),
        ("name", "twitter:description"),
    ]

    for attr, value in selectors:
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
            summary = clean_text(
                node.get_text(" ", strip=True)
            )

            if len(summary) >= 25:
                return summary

    return ""


# ============================================================
# 文章正文
# ============================================================

def extract_article_body(soup):
    # 日经文章简化页面的主要正文区域
    selectors = [
        "#contentDiv",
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


def make_fallback_summary(paragraphs):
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

def extract_published_date(soup, fallback=None):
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
# 单篇文章处理
# ============================================================

def build_item(item):
    logging.info("读取文章：%s", item["title"])

    # 使用日经文章简化版页面
    detail_url = item["link"]

    if "?" in detail_url:
        detail_url += "&print=1"
    else:
        detail_url += "?print=1"

    soup = get_soup(detail_url)

    summary = ""
    published = item.get("published")

    if soup:
        # 第一优先级：网页原生摘要
        summary = extract_native_summary(soup)

        if summary:
            logging.info("摘要来源：网页原生摘要")
        else:
            logging.info("没有原生摘要，提取正文")

            paragraphs = extract_article_body(soup)

            summary = make_fallback_summary(
                paragraphs
            )

            if summary:
                logging.info(
                    "摘要来源：正文多个段落概括"
                )
            else:
                logging.warning("正文摘要提取失败")

        published = extract_published_date(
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
# RSS 输出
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
        BASE_URLS[0] + CATEGORY_PATH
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
    logging.info("新闻数量：%s", len(items))


# ============================================================
# 主程序
# ============================================================

def main():
    logging.info("=" * 65)
    logging.info("开始抓取日经中文网：中国栏目")
    logging.info("新方案：dt a + print=1")
    logging.info("=" * 65)

    # 第一步：获取栏目新闻列表
    all_items = fetch_category()

    if not all_items:
        raise RuntimeError("没有找到中国栏目新闻")

    logging.info("栏目新闻总数：%s", len(all_items))

    # 第二步：逐篇获取文章和摘要
    final_items = []

    for index, item in enumerate(all_items, 1):
        logging.info(
            "处理第 %s/%s 篇",
            index,
            len(all_items)
        )

        try:
            result = build_item(item)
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
        raise RuntimeError(
            "没有生成有效新闻，不覆盖原有 RSS"
        )

    # 第三步：生成 RSS
    write_rss(final_items)

    logging.info("=" * 65)
    logging.info("日经中文网中国栏目 RSS 制作完成")
    logging.info("最终新闻数量：%s", len(final_items))
    logging.info("=" * 65)


if __name__ == "__main__":
    main()
