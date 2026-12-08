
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
# ============================================================

BASE_URL = "https://zh.cn.nikkei.com"
CATEGORY_URL = BASE_URL + "/china.html"
FEED_FILE = "feed.xml"

MAX_ITEMS = 30
MAX_PAGES = 3
RETRY_TIMES = 5
REQUEST_DELAY = 1.5

# 摘要长度设置
SUMMARY_TARGET = 320
SUMMARY_MAX = 500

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


def is_boilerplate(text):
    """
    识别并排除网站固定介绍、注册提示等无关内容。
    """

    text = clean_text(text)

    if not text:
        return True

    bad_phrases = [
        "日经中文网官方网站",
        "日经中文网是日本经济新闻社的中文财经网站",
        "提供日本、中国、欧美财经金融信息",
        "欢迎注册日经中文网",
        "欢迎注册日經中文網",
        "免費註冊",
        "免费注册",
        "请登录",
        "版权所有",
        "RSS订阅",
        "RSS訂閱",
    ]

    if any(phrase in text for phrase in bad_phrases):
        return True

    if (
        "日经中文网" in text
        and "日本经济新闻社" in text
        and len(text) < 250
    ):
        return True

    return False


def get_soup(url):
    """
    请求网页：
    1. 使用同一个 Session 保持 Cookie。
    2. HTTP 202 时等待并重试。
    3. 重新访问首页刷新会话。
    4. 只接受有效的 HTTP 200 新闻网页。
    """

    for attempt in range(1, RETRY_TIMES + 1):

        if attempt == 1:
            time.sleep(REQUEST_DELAY)
        else:
            wait_seconds = min(5 * attempt, 25)

            logging.info(
                "等待 %s 秒后进行第 %s 次重试",
                wait_seconds,
                attempt
            )

            time.sleep(wait_seconds)

        try:
            response = session.get(
                url,
                timeout=35,
                allow_redirects=True
            )

            logging.info(
                "请求：%s | 第 %s/%s 次 | HTTP %s | %s 字节",
                url,
                attempt,
                RETRY_TIMES,
                response.status_code,
                len(response.content)
            )

            if response.status_code == 202:

                logging.warning(
                    "网站返回 HTTP 202，当前响应不是有效新闻页面"
                )

                if attempt < RETRY_TIMES:

                    try:
                        logging.info("重新访问首页，刷新会话")

                        session.get(
                            BASE_URL + "/",
                            timeout=30,
                            allow_redirects=True
                        )

                    except requests.RequestException as e:
                        logging.warning(
                            "刷新会话失败：%s",
                            e
                        )

                continue

            if response.status_code != 200:

                logging.warning(
                    "网页返回 HTTP %s",
                    response.status_code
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

                logging.warning(
                    "页面正文过短，不是有效新闻页面"
                )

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

            if any(
                word in lower_text
                for word in blocked_words
            ):

                logging.warning(
                    "页面疑似验证或拦截页面"
                )

                continue

            logging.info(
                "页面获取成功：%s | 标题：%s",
                url,
                title
            )

            return soup

        except requests.RequestException as e:

            logging.warning(
                "第 %s 次请求异常：%s",
                attempt,
                e
            )

    logging.error(
        "连续 %s 次请求仍未获得有效页面：%s",
        RETRY_TIMES,
        url
    )

    return None


# ============================================================
# 新闻链接识别
# ============================================================

def is_china_article(url):
    """
    只接受日经中文网中国栏目下的文章。
    """

    parsed = urlparse(url)

    host = parsed.netloc.lower()

    if host and host not in (
        "zh.cn.nikkei.com",
        "cn.nikkei.com",
    ):
        return False

    path = parsed.path.lower()

    if not path.endswith(".html"):
        return False

    if not path.startswith("/china/"):
        return False

    parts = [
        part for part in path.split("/")
        if part
    ]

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

    if not re.search(r"\d{4,}", filename):
        return False

    return True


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
            year, month, day = map(
                int,
                match.groups()
            )

            return datetime(
                year,
                month,
                day,
                tzinfo=timezone.utc
            )

        except ValueError:
            continue

    return None


def find_card(anchor):
    """
    从文章链接向上寻找新闻卡片。
    """

    for parent in anchor.parents:

        if parent.name not in (
            "li",
            "article",
            "div",
            "section",
        ):
            continue

        text = clean_text(
            parent.get_text(" ", strip=True)
        )

        if not 30 <= len(text) <= 1800:
            continue

        links = parent.find_all(
            "a",
            href=True
        )

        article_links = [
            link
            for link in links
            if is_china_article(
                urljoin(BASE_URL, link["href"])
            )
        ]

        if len(article_links) <= 2:
            return parent

    return anchor.parent


def extract_category_items(soup):
    """
    从中国栏目页面提取文章标题、链接、摘要和日期。
    """

    results = []
    seen = set()

    for anchor in soup.find_all(
        "a",
        href=True
    ):

        url = urljoin(
            BASE_URL,
            anchor["href"]
        )

        url = url.split("#")[0]

        if not is_china_article(url):
            continue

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
            title,
            "",
            1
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

        published = extract_date(card_text)

        results.append({
            "title": title,
            "link": url,
            "category_summary": summary[:600],
            "published": published,
        })

    return results


# ============================================================
# 分页
# ============================================================

def get_page_url(page):

    if page == 0:
        return CATEGORY_URL

    return (
        CATEGORY_URL
        + "?start="
        + str(page * 20)
    )


# ============================================================
# 文章原生摘要提取
# ============================================================

def extract_native_summary(soup):
    """
    优先提取文章网页自己的摘要。
    排除网站固定介绍。
    """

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

        if (
            len(summary) >= 25
            and not is_boilerplate(summary)
        ):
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

        if (
            len(summary) >= 25
            and not is_boilerplate(summary)
        ):
            return summary

    return ""


# ============================================================
# 正文提取
# ============================================================

def extract_article_body(soup):
    """
    提取文章正文段落，排除导航、推荐和注册信息。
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

        if node and len(
            clean_text(
                node.get_text(" ", strip=True)
            )
        ) > 200:

            container = node
            break

    if container is None:
        container = soup.body or soup

    # 删除非正文内容
    for node in container.select(
        "script, style, nav, header, footer, aside, "
        ".related, .recommend, .share, .breadcrumb, "
        ".pagination, .tags, .article-info, "
        ".advertisement, .social, .comment"
    ):
        node.decompose()

    paragraphs = []
    seen = set()

    for node in container.find_all("p"):

        paragraph = clean_text(
            node.get_text(" ", strip=True)
        )

        if len(paragraph) < 30:
            continue

        if paragraph in seen:
            continue

        if is_boilerplate(paragraph):
            continue

        if any(
            word in paragraph
            for word in (
                "请登录",
                "免費註冊",
                "免费注册",
                "欢迎注册日经中文网",
                "歡迎註冊日經中文網",
                "版权所有",
                "RSS订阅",
                "分享本文",
                "相关新闻",
                "相关阅读",
                "推荐阅读",
            )
        ):
            continue

        seen.add(paragraph)
        paragraphs.append(paragraph)

    logging.info(
        "正文提取到有效段落：%s 个",
        len(paragraphs)
    )

    return paragraphs


# ============================================================
# 摘要长度和句子处理
# ============================================================

def cut_at_sentence(text, limit):
    """
    尽量在完整句子处截断。
    """

    text = clean_text(text)

    if len(text) <= limit:
        return text

    part = text[:limit]

    positions = [
        part.rfind("。"),
        part.rfind("！"),
        part.rfind("？"),
        part.rfind("；"),
    ]

    last_stop = max(positions)

    if last_stop >= int(limit * 0.55):
        return part[:last_stop + 1]

    return part.rstrip("，、；： ")


def make_fallback_summary(paragraphs):
    """
    没有网页原生摘要时：
    从正文多个段落提取主要信息。
    """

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

        if paragraph in selected:
            continue

        remaining = SUMMARY_MAX - total

        if remaining <= 0:
            break

        if len(paragraph) > remaining:

            paragraph = cut_at_sentence(
                paragraph,
                remaining
            )

        if len(paragraph) < 30:
            continue

        selected.append(paragraph)
        total += len(paragraph)

        if total >= SUMMARY_TARGET:
            break

    summary = " ".join(selected)

    return cut_at_sentence(
        summary,
        SUMMARY_MAX
    )


def expand_native_summary(native_summary, paragraphs):
    """
    保留网页原生摘要作为开头。
    原生摘要不足时，结合正文补充信息。
    """

    native_summary = clean_text(
        native_summary
    )

    if (
        not native_summary
        or is_boilerplate(native_summary)
    ):
        return make_fallback_summary(paragraphs)

    # 原生摘要已经足够长，直接使用
    if len(native_summary) >= 260:

        return cut_at_sentence(
            native_summary,
            SUMMARY_MAX
        )

    result = [native_summary]
    total = len(native_summary)

    for paragraph in paragraphs:

        paragraph = clean_text(paragraph)

        if len(paragraph) < 30:
            continue

        if is_boilerplate(paragraph):
            continue

        # 避免明显重复
        if paragraph in native_summary:
            continue

        if native_summary in paragraph:
            continue

        if paragraph[:50] in native_summary:
            continue

        if native_summary[:50] in paragraph:
            continue

        remaining = SUMMARY_MAX - total

        if remaining <= 0:
            break

        if len(paragraph) > remaining:

            paragraph = cut_at_sentence(
                paragraph,
                remaining
            )

        if len(paragraph) < 30:
            continue

        result.append(paragraph)
        total += len(paragraph)

        if total >= SUMMARY_TARGET:
            break

    summary = " ".join(result)

    return cut_at_sentence(
        summary,
        SUMMARY_MAX
    )


# ============================================================
# 发布时间提取
# ============================================================

def extract_published_date(soup, fallback=None):
    """
    优先提取文章页面提供的发布时间。
    """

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
                dt = dt.replace(
                    tzinfo=timezone.utc
                )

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

    parsed = extract_date(
        page_text[:1500]
    )

    if parsed:
        return parsed

    return (
        fallback
        or datetime.now(timezone.utc)
    )


# ============================================================
# 单篇文章处理
# ============================================================

def build_item(item):

    logging.info(
        "读取文章：%s",
        item["title"]
    )

    soup = get_soup(item["link"])

    summary = ""
    published = item.get("published")

    if soup:

        # 第一优先级：网页原生摘要
        native_summary = extract_native_summary(
            soup
        )

        # 同时提取正文，用来补足过短摘要
        paragraphs = extract_article_body(
            soup
        )

        if native_summary:

            summary = expand_native_summary(
                native_summary,
                paragraphs
            )

            if len(summary) > len(native_summary):

                logging.info(
                    "摘要来源：网页原生摘要 + 正文补充，共 %s 字",
                    len(summary)
                )

            else:

                logging.info(
                    "摘要来源：网页原生摘要，共 %s 字",
                    len(summary)
                )

        else:

            summary = make_fallback_summary(
                paragraphs
            )

            if summary:

                logging.info(
                    "摘要来源：正文多个段落，共 %s 字",
                    len(summary)
                )

            else:

                logging.warning(
                    "正文摘要提取失败"
                )

        published = extract_published_date(
            soup,
            published
        )

    # 文章页面访问失败时，使用栏目页已有摘要
    if (
        not summary
        or is_boilerplate(summary)
    ):

        summary = item.get(
            "category_summary",
            ""
        )

    if (
        not summary
        or is_boilerplate(summary)
    ):

        summary = item["title"]

    logging.info(
        "最终摘要长度：%s 字",
        len(summary)
    )

    return {
        "title": item["title"],
        "link": item["link"],
        "description": summary,
        "published": (
            published
            or datetime.now(timezone.utc)
        ),
    }


# ============================================================
# RSS 输出
# ============================================================

def add_text(parent, tag, value):

    node = ET.SubElement(
        parent,
        tag
    )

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

    channel = ET.SubElement(
        rss,
        "channel"
    )

    add_text(
        channel,
        "title",
        "日经中文网 - 中国"
    )

    add_text(
        channel,
        "link",
        CATEGORY_URL
    )

    add_text(
        channel,
        "description",
        "日本经济新闻中文版：中国栏目最新新闻"
    )

    add_text(
        channel,
        "language",
        "zh-TW"
    )

    add_text(
        channel,
        "generator",
        "GitHub Actions Nikkei RSS"
    )

    add_text(
        channel,
        "lastBuildDate",
        format_datetime(
            datetime.now(timezone.utc)
        )
    )

    for item in items:

        node = ET.SubElement(
            channel,
            "item"
        )

        add_text(
            node,
            "title",
            item["title"]
        )

        add_text(
            node,
            "link",
            item["link"]
        )

        add_text(
            node,
            "guid",
            item["link"]
        )

        add_text(
            node,
            "description",
            item["description"]
        )

        add_text(
            node,
            "pubDate",
            format_datetime(
                item["published"]
            )
        )

    tree = ET.ElementTree(rss)

    ET.indent(
        tree,
        space="  ",
        level=0
    )

    tree.write(
        FEED_FILE,
        encoding="utf-8",
        xml_declaration=True
    )

    logging.info(
        "RSS 文件生成成功：%s",
        FEED_FILE
    )

    logging.info(
        "RSS 新闻数量：%s",
        len(items)
    )


# ============================================================
# 主程序
# ============================================================

def main():

    logging.info("=" * 65)
    logging.info(
        "开始抓取日经中文网：中国栏目"
    )
    logging.info(
        "来源：%s",
        CATEGORY_URL
    )
    logging.info(
        "摘要目标长度：%s 字，最大长度：%s 字",
        SUMMARY_TARGET,
        SUMMARY_MAX
    )
    logging.info("=" * 65)

    # 第一步：访问首页，尝试建立会话
    logging.info(
        "访问日经中文网首页，建立会话"
    )

    homepage = get_soup(
        BASE_URL + "/"
    )

    if homepage is None:

        raise RuntimeError(
            "日经中文网首页连续请求失败，无法建立有效会话"
        )

    logging.info(
        "首页访问成功，准备抓取中国栏目"
    )

    time.sleep(3)

    # 第二步：抓取中国栏目
    all_items = []
    seen = set()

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
                    "中国栏目首页连续请求失败"
                )

            logging.warning(
                "后续分页无法访问，停止继续抓取"
            )

            break

        items = extract_category_items(
            soup
        )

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

    logging.info(
        "栏目新闻总数：%s",
        len(all_items)
    )

    all_items = all_items[:MAX_ITEMS]

    # 第三步：读取文章，提取摘要和发布时间
    final_items = []

    for index, item in enumerate(
        all_items,
        1
    ):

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
                "文章处理出现异常：%s",
                item["title"]
            )

            # 保留栏目页标题和已有摘要
            fallback = (
                item.get("category_summary")
                or item["title"]
            )

            if is_boilerplate(fallback):
                fallback = item["title"]

            final_items.append({
                "title": item["title"],
                "link": item["link"],
                "description": fallback,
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

    # 第四步：生成 RSS
    write_rss(final_items)

    logging.info("=" * 65)
    logging.info(
        "日经中文网中国栏目 RSS 制作完成"
    )
    logging.info(
        "最终新闻数量：%s",
        len(final_items)
    )
    logging.info(
        "输出文件：%s",
        FEED_FILE
    )
    logging.info("=" * 65)


if __name__ == "__main__":
    main()
