
import re
import time
import logging
import requests
import urllib3
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, urlunparse
from email.utils import format_datetime
from datetime import datetime, timezone
from html import unescape

# ============================================================
# 日经中文网：中国栏目 RSS
# 通过日经中文网的 AWS 入口抓取
# RSS 文章链接仍保留原站域名
# ============================================================

BASE_URL = "https://zh.cn.nikkei.com"
CATEGORY_URL = BASE_URL + "/china.html"

# 日经中文网目前可检索到的 AWS 负载均衡入口
ORIGIN_HOST = "elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com"
ORIGIN_BASE = "https://" + ORIGIN_HOST

FEED_FILE = "feed.xml"

MAX_ITEMS = 30
MAX_PAGES = 3
RETRY_TIMES = 4
REQUEST_DELAY = 1.5

SUMMARY_TARGET = 320
SUMMARY_MAX = 500
NATIVE_MIN_LENGTH = 260

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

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
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Host": "zh.cn.nikkei.com",
    "Referer": BASE_URL + "/",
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


def to_origin_url(url):
    """
    将原站 URL 转换为 AWS 入口 URL。
    路径和查询参数保持不变。
    """

    parsed = urlparse(url)

    return urlunparse((
        "https",
        ORIGIN_HOST,
        parsed.path or "/",
        parsed.params,
        parsed.query,
        ""
    ))


def is_boilerplate(text):
    text = clean_text(text)

    blocked = [
        "日经中文网官方网站",
        "日經中文網官方網站",
        "日本经济新闻社的中文财经网站",
        "日本經濟新聞社的中文財經網站",
        "提供日本、中国、欧美财经金融信息",
        "提供日本、中國、歐美財經金融資訊",
        "欢迎注册日经中文网",
        "歡迎註冊日經中文網",
        "免费注册",
        "免費註冊",
        "请登录",
        "請登入",
        "RSS订阅",
        "RSS訂閱",
        "版权所有",
        "Copyright",
    ]

    return any(x.lower() in text.lower() for x in blocked)


# ============================================================
# 网页请求
# ============================================================

def get_soup(url):
    """
    直接通过 AWS 入口请求原站页面。
    不再先访问原站首页建立会话。
    """

    origin_url = to_origin_url(url)

    for attempt in range(1, RETRY_TIMES + 1):

        if attempt > 1:
            wait_seconds = min(attempt * 5, 20)
            logging.info("等待 %s 秒后重试", wait_seconds)
            time.sleep(wait_seconds)
        else:
            time.sleep(REQUEST_DELAY)

        try:
            response = session.get(
                origin_url,
                timeout=40,
                allow_redirects=True,
                verify=False
            )

            logging.info(
                "请求：%s | 入口：AWS | 第 %s/%s 次 | "
                "HTTP %s | %s 字节",
                url,
                attempt,
                RETRY_TIMES,
                response.status_code,
                len(response.content)
            )

            if response.status_code != 200:
                logging.warning(
                    "AWS 入口返回 HTTP %s",
                    response.status_code
                )

                if response.status_code == 202:
                    logging.warning(
                        "仍收到 HTTP 202，响应开头：%s",
                        response.text[:250].replace("\n", " ")
                    )

                continue

            response.encoding = (
                response.apparent_encoding or "utf-8"
            )

            soup = BeautifulSoup(
                response.text,
                "html.parser"
            )

            title = (
                soup.title.get_text(" ", strip=True)
                if soup.title else ""
            )

            page_text = clean_text(
                soup.get_text(" ", strip=True)
            )

            if len(page_text) < 100:
                logging.warning("页面内容过短")
                continue

            lower_text = (
                title + " " + page_text[:1500]
            ).lower()

            blocked_words = [
                "access denied",
                "request blocked",
                "verify you are human",
                "robot check",
                "captcha",
            ]

            if any(x in lower_text for x in blocked_words):
                logging.warning("页面疑似被拦截")
                continue

            logging.info(
                "页面获取成功：%s | 标题：%s",
                url,
                title
            )

            return soup

        except requests.RequestException as e:
            logging.warning(
                "请求异常，第 %s 次：%s",
                attempt,
                e
            )

    logging.error("无法获取页面：%s", url)
    return None


# ============================================================
# 新闻链接识别
# ============================================================

def is_china_article(url):
    parsed = urlparse(url)

    host = parsed.netloc.lower()

    allowed_hosts = {
        "zh.cn.nikkei.com",
        "cn.nikkei.com",
        ORIGIN_HOST,
    }

    if host and host not in allowed_hosts:
        return False

    path = parsed.path.lower()

    if not path.endswith(".html"):
        return False

    if not path.startswith("/china/"):
        return False

    parts = [x for x in path.split("/") if x]

    if len(parts) < 2:
        return False

    filename = parts[-1]

    excluded = {
        "china.html",
        "index.html",
        "ceconomy.html",
        "politicsasociety.html",
    }

    if filename in excluded:
        return False

    return bool(re.search(r"\d{4,}", filename))


def extract_date(text):
    if not text:
        return None

    patterns = [
        r"(20\d{2})[年/\-.](\d{1,2})[月/\-.](\d{1,2})日?",
        r"(20\d{2})(\d{2})(\d{2})",
    ]

    for pattern in patterns:
        match = re.search(pattern, text)

        if not match:
            continue

        try:
            year, month, day = map(int, match.groups())

            return datetime(
                year,
                month,
                day,
                tzinfo=timezone.utc
            )

        except ValueError:
            pass

    return None


def find_card(anchor):
    for parent in anchor.parents:

        if parent.name not in (
            "li", "article", "div", "section"
        ):
            continue

        text = clean_text(
            parent.get_text(" ", strip=True)
        )

        if not 30 <= len(text) <= 1800:
            continue

        links = parent.find_all("a", href=True)

        article_links = [
            x for x in links
            if is_china_article(
                urljoin(BASE_URL, x["href"])
            )
        ]

        if len(article_links) <= 2:
            return parent

    return anchor.parent


def extract_category_items(soup):
    results = []
    seen = set()

    for anchor in soup.find_all("a", href=True):

        url = urljoin(BASE_URL, anchor["href"])
        url = url.split("#")[0]

        if not is_china_article(url):
            continue

        # 统一输出原站域名
        parsed = urlparse(url)

        url = urlunparse((
            "https",
            "zh.cn.nikkei.com",
            parsed.path,
            parsed.params,
            parsed.query,
            ""
        ))

        title = clean_text(
            anchor.get_text(" ", strip=True)
        )

        if not title or len(title) < 5:
            continue

        if url in seen:
            continue

        seen.add(url)

        card = find_card(anchor)

        card_text = clean_text(
            card.get_text(" ", strip=True)
        )

        summary = card_text.replace(
            title, "", 1
        ).strip()

        summary = re.sub(
            r"20\d{2}[年/\-.]\d{1,2}[月/\-.]\d{1,2}日?",
            "",
            summary
        )

        summary = clean_text(summary)

        if (
            summary == title
            or len(summary) < 25
            or is_boilerplate(summary)
        ):
            summary = ""

        results.append({
            "title": title,
            "link": url,
            "category_summary": summary[:600],
            "published": extract_date(card_text),
        })

    return results


# ============================================================
# 分页
# ============================================================

def get_page_url(page):
    if page == 0:
        return CATEGORY_URL

    return CATEGORY_URL + "?start=" + str(page * 20)


# ============================================================
# 原生摘要提取
# ============================================================

def extract_native_summary(soup):
    meta_selectors = [
        ("property", "og:description"),
        ("name", "description"),
        ("name", "twitter:description"),
    ]

    for attr, value in meta_selectors:

        node = soup.find(
            "meta",
            attrs={attr: value}
        )

        if not node:
            continue

        summary = clean_text(
            node.get("content", "")
        )

        if len(summary) >= 25 and not is_boilerplate(summary):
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

        if not node:
            continue

        summary = clean_text(
            node.get_text(" ", strip=True)
        )

        if len(summary) >= 25 and not is_boilerplate(summary):
            return summary

    return ""


# ============================================================
# 正文提取
# ============================================================

def extract_article_body(soup):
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

        if node and len(
            clean_text(node.get_text(" ", strip=True))
        ) > 200:

            container = node
            break

    if container is None:
        container = soup.body or soup

    # 复制节点，避免修改原页面
    container = BeautifulSoup(
        str(container),
        "html.parser"
    )

    for node in container.select(
        "script, style, nav, header, footer, aside, "
        ".related, .recommend, .share, .breadcrumb, "
        ".pagination, .tags, .article-info"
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

        if is_boilerplate(text):
            continue

        seen.add(text)
        paragraphs.append(text)

    logging.info(
        "正文提取到有效段落：%s 个",
        len(paragraphs)
    )

    return paragraphs


# ============================================================
# 摘要整理
# ============================================================

def cut_at_sentence(text, max_length):
    text = clean_text(text)

    if len(text) <= max_length:
        return text

    text = text[:max_length]

    positions = [
        text.rfind("。"),
        text.rfind("！"),
        text.rfind("？"),
        text.rfind("；"),
    ]

    last_stop = max(positions)

    if last_stop >= int(max_length * 0.55):
        return text[:last_stop + 1]

    return text.rstrip("，,、；; ") + "……"


def make_fallback_summary(paragraphs):
    if not paragraphs:
        return ""

    selected = []
    total = 0

    for paragraph in paragraphs:

        paragraph = clean_text(paragraph)

        if len(paragraph) < 30:
            continue

        if is_boilerplate(paragraph):
            continue

        selected.append(paragraph)
        total += len(paragraph)

        if total >= SUMMARY_TARGET:
            break

    if not selected:
        return ""

    return cut_at_sentence(
        " ".join(selected),
        SUMMARY_MAX
    )


def expand_native_summary(native_summary, paragraphs):
    """
    原生摘要优先。
    太短时结合正文补充，避免只显示一句话。
    """

    native_summary = clean_text(native_summary)

    if not native_summary:
        return make_fallback_summary(paragraphs)

    if len(native_summary) >= NATIVE_MIN_LENGTH:
        return cut_at_sentence(
            native_summary,
            SUMMARY_MAX
        )

    if not paragraphs:
        return native_summary

    parts = [native_summary]
    total = len(native_summary)

    for paragraph in paragraphs:

        paragraph = clean_text(paragraph)

        if len(paragraph) < 30:
            continue

        # 避免把原生摘要已经包含的段落重复添加
        if paragraph in native_summary:
            continue

        if native_summary in paragraph and len(paragraph) < 500:
            continue

        parts.append(paragraph)
        total += len(paragraph)

        if total >= SUMMARY_TARGET:
            break

    combined = " ".join(parts)

    return cut_at_sentence(
        combined,
        SUMMARY_MAX
    )


# ============================================================
# 发布时间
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

    time_node = soup.find("time")

    if time_node:

        value = (
            time_node.get("datetime", "")
            or time_node.get_text(" ", strip=True)
        )

        parsed = extract_date(value)

        if parsed:
            return parsed

    page_text = clean_text(
        soup.get_text(" ", strip=True)
    )

    parsed = extract_date(page_text[:1500])

    if parsed:
        return parsed

    return fallback or datetime.now(timezone.utc)


# ============================================================
# 单篇文章处理
# ============================================================

def build_item(item):
    logging.info("读取文章：%s", item["title"])

    soup = get_soup(item["link"])

    summary = ""
    published = item.get("published")

    if soup:

        native_summary = extract_native_summary(soup)
        paragraphs = extract_article_body(soup)

        if native_summary:
            logging.info(
                "摘要来源：文章网页原生摘要"
            )

            summary = expand_native_summary(
                native_summary,
                paragraphs
            )

            if len(native_summary) < NATIVE_MIN_LENGTH:
                logging.info(
                    "原生摘要较短，结合正文补充"
                )

        else:
            logging.info(
                "网页没有可用原生摘要，使用正文多个段落"
            )

            summary = make_fallback_summary(
                paragraphs
            )

        published = extract_published_date(
            soup,
            published
        )

    # 文章页访问失败时，使用栏目卡片摘要
    if not summary:
        summary = item.get("category_summary", "")

    if not summary:
        summary = item["title"]

    logging.info(
        "最终摘要长度：%s 字",
        len(summary)
    )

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

    add_text(channel, "title", "日经中文网 - 中国")
    add_text(channel, "link", CATEGORY_URL)
    add_text(
        channel,
        "description",
        "日本经济新闻中文版：中国栏目最新新闻"
    )
    add_text(channel, "language", "zh-TW")
    add_text(channel, "generator", "GitHub Actions Nikkei RSS")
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

    ET.indent(tree, space="  ", level=0)

    tree.write(
        FEED_FILE,
        encoding="utf-8",
        xml_declaration=True
    )

    logging.info("RSS 文件生成成功：%s", FEED_FILE)
    logging.info("RSS 新闻数量：%s", len(items))


# ============================================================
# 主程序
# ============================================================

def main():
    logging.info("=" * 65)
    logging.info("开始抓取日经中文网：中国栏目")
    logging.info("栏目地址：%s", CATEGORY_URL)
    logging.info("抓取入口：%s", ORIGIN_BASE)
    logging.info(
        "摘要目标长度：%s 字，最大长度：%s 字",
        SUMMARY_TARGET,
        SUMMARY_MAX
    )
    logging.info("不再访问原站首页，直接抓取中国栏目")
    logging.info("=" * 65)

    all_items = []
    seen = set()

    # 第一步：直接读取中国栏目
    for page in range(MAX_PAGES):

        url = get_page_url(page)

        logging.info(
            "读取中国栏目第 %s 页：%s",
            page + 1,
            url
        )

        soup = get_soup(url)

        if soup is None:

            if page == 0:
                raise RuntimeError(
                    "通过 AWS 入口仍无法读取中国栏目。"
                    "请检查日志中的 HTTP 状态和响应内容。"
                )

            logging.warning(
                "后续分页无法访问，停止继续抓取"
            )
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

        logging.info(
            "本页新增新闻：%s",
            new_count
        )

        if len(all_items) >= MAX_ITEMS:
            break

        if not items or new_count == 0:
            break

        time.sleep(2)

    if not all_items:
        raise RuntimeError(
            "没有识别到中国栏目文章。"
            "本次不生成 feed.xml，以免覆盖已有 RSS。"
        )

    all_items = all_items[:MAX_ITEMS]

    logging.info(
        "栏目新闻总数：%s",
        len(all_items)
    )

    # 第二步：读取文章正文和摘要
    final_items = []

    for index, item in enumerate(all_items, 1):

        logging.info(
            "处理第 %s/%s 篇：%s",
            index,
            len(all_items),
            item["title"]
        )

        try:
            result = build_item(item)
            final_items.append(result)

        except Exception:
            logging.exception(
                "文章处理异常：%s",
                item["title"]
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
        raise RuntimeError(
            "没有生成有效新闻，不覆盖原有 RSS"
        )

    # 第三步：生成 RSS
    write_rss(final_items)

    logging.info("=" * 65)
    logging.info("日经中文网中国栏目 RSS 制作完成")
    logging.info("最终新闻数量：%s", len(final_items))
    logging.info("输出文件：%s", FEED_FILE)
    logging.info("=" * 65)


if __name__ == "__main__":
    main()
