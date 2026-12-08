
import re
import time
import logging
import subprocess
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse, urlunparse, parse_qs, urlencode
from email.utils import parsedate_to_datetime, format_datetime
from datetime import datetime, timezone
from html import unescape


# ============================================================
# 日经中文网官方 RSS 摘要增强版
# 通过 AWS 入口连接，保留官方域名进行 HTTPS 验证
# ============================================================

FEED_FILE = "feed.xml"

RSS_URL = "https://zh.cn.nikkei.com/rss.html"

AWS_ELB = "elb-cn-nikkei-1177264504.ap-east-1.elb.amazonaws.com"

MAX_ITEMS = 30
REQUEST_DELAY = 1.2

HEADERS = [
    "Accept: application/rss+xml, application/xml, text/xml, */*",
    "Accept-Language: zh-TW,zh-CN;q=0.9,en-US;q=0.8",
]

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36"
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)


# ============================================================
# 日志与文本处理
# ============================================================

def clean_text(value):
    if not value:
        return ""

    value = unescape(str(value))

    value = BeautifulSoup(
        value,
        "html.parser"
    ).get_text(" ", strip=True)

    value = re.sub(r"\s+", " ", value)

    return value.strip()


def local_name(tag):
    return tag.tag.split("}")[-1].lower()


def child_text(parent, names):
    names = [x.lower() for x in names]

    for child in list(parent):
        if local_name(child) in names:
            return "".join(child.itertext()).strip()

    return ""


def parse_date(value):
    if not value:
        return datetime.now(timezone.utc)

    try:
        dt = parsedate_to_datetime(value)

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return dt.astimezone(timezone.utc)

    except Exception:
        pass

    try:
        dt = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return dt.astimezone(timezone.utc)

    except Exception:
        return datetime.now(timezone.utc)


def usable_summary(summary, title=""):
    summary = clean_text(summary)
    title = clean_text(title)

    if len(summary) < 25:
        return False

    if summary == title:
        return False

    # 排除日经中文网 RSS 和网页中的固定网站介绍
    boilerplate_phrases = [
        "日经中文网官方网站",
        "日经中文网是日本经济新闻社的中文财经网站",
        "提供日本、中国、欧美财经金融信息",
        "日本经济新闻社版权所有",
        "日經中文網官方網站",
    ]

    for phrase in boilerplate_phrases:
        if phrase in summary:
            return False

    # 排除明显不是文章内容的通用网站介绍
    if (
        "日经中文网" in summary
        and "日本经济新闻社" in summary
        and len(summary) < 200
    ):
        return False

    return True


# ============================================================
# 核心请求函数
# ============================================================

def fetch_url(url, purpose="网页"):
    """
    使用 curl --connect-to：

    URL 主机名仍为日经官方域名；
    TCP 连接转到 AWS ELB；
    TLS SNI 和证书验证仍使用官方域名。

    不关闭 HTTPS 证书验证。
    """

    parsed = urlparse(url)
    host = parsed.hostname

    if host not in (
        "zh.cn.nikkei.com",
        "cn.nikkei.com"
    ):
        logging.warning(
            "拒绝非日经官方域名：%s",
            url
        )
        return None

    command = [
        "curl",
        "--silent",
        "--show-error",
        "--location",
        "--compressed",
        "--max-time", "35",
        "--connect-timeout", "15",
        "--connect-to",
        f"{host}:443:{AWS_ELB}:443",
        "--user-agent",
        USER_AGENT,
    ]

    for header in HEADERS:
        command.extend(["-H", header])

    command.extend([
        "--write-out",
        "\n__HTTP_STATUS__:%{http_code}",
        url
    ])

    for attempt in range(1, 3):

        try:
            result = subprocess.run(
                command,
                capture_output=True,
                timeout=45
            )

            output = result.stdout

            marker = b"\n__HTTP_STATUS__:"

            if marker not in output:
                logging.warning(
                    "%s没有取得 HTTP 状态码：%s",
                    purpose,
                    result.stderr.decode(
                        "utf-8",
                        errors="replace"
                    )[:500]
                )
                continue

            body, status_part = output.rsplit(
                marker,
                1
            )

            status_text = status_part.decode(
                "ascii",
                errors="replace"
            ).strip()

            try:
                status = int(status_text)
            except ValueError:
                status = 0

            logging.info(
                "%s | HTTP %s | %s 字节 | %s",
                purpose,
                status,
                len(body),
                url
            )

            if status == 200 and len(body) > 50:
                return body

            logging.warning(
                "%s未取得有效内容",
                purpose
            )

            if result.stderr:
                logging.warning(
                    "curl 信息：%s",
                    result.stderr.decode(
                        "utf-8",
                        errors="replace"
                    )[:300]
                )

        except subprocess.TimeoutExpired:
            logging.warning(
                "%s请求超时（第 %s 次）",
                purpose,
                attempt
            )

        except Exception as e:
            logging.warning(
                "%s请求异常：%s",
                purpose,
                e
            )

        time.sleep(2)

    return None


# ============================================================
# 官方 RSS 解析
# ============================================================

def parse_official_rss(content):
    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        logging.error("RSS XML 解析失败：%s", e)
        return []

    items = []

    for node in root.iter():

        if local_name(node) != "item":
            continue

        title = clean_text(
            child_text(node, ["title"])
        )

        link = clean_text(
            child_text(node, ["link"])
        )

        description = clean_text(
            child_text(node, ["description", "summary"])
        )

        pub_date = child_text(
            node,
            ["pubDate", "published", "updated", "date"]
        )

        if not title or not link:
            continue

        link = urljoin(
            RSS_URL,
            link
        )

        parsed = urlparse(link)

        if parsed.hostname not in (
            "zh.cn.nikkei.com",
            "cn.nikkei.com"
        ):
            logging.warning(
                "跳过非日经新闻链接：%s",
                link
            )
            continue

        items.append({
            "title": title,
            "link": link,
            "rss_summary": description,
            "published": parse_date(pub_date),
        })

    return items


def fetch_official_rss():
    logging.info("=" * 65)
    logging.info("读取日经中文网官方 RSS")
    logging.info("官方地址：%s", RSS_URL)
    logging.info("网络连接：AWS ELB 备用入口")
    logging.info("=" * 65)

    content = fetch_url(
        RSS_URL,
        "官方 RSS"
    )

    if content is None:
        raise RuntimeError(
            "通过 AWS 入口仍无法读取官方 RSS"
        )

    items = parse_official_rss(content)

    if not items:
        logging.error(
            "RSS 页面取得成功，但没有解析出新闻条目"
        )
        logging.info(
            "响应开头：%s",
            content[:500].decode(
                "utf-8",
                errors="replace"
            )
        )
        raise RuntimeError(
            "官方 RSS 没有有效新闻条目"
        )

    logging.info(
        "官方 RSS 获取成功：%s 篇",
        len(items)
    )

    for item in items[:5]:
        logging.info(
            "新闻：%s",
            item["title"]
        )

    return items[:MAX_ITEMS]


# ============================================================
# 文章页面摘要提取
# ============================================================

def make_print_url(url):
    parsed = urlparse(url)

    params = parse_qs(parsed.query)
    params["print"] = ["1"]

    return urlunparse((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        parsed.params,
        urlencode(params, doseq=True),
        ""
    ))


def extract_native_summary(soup):
    """
    第一优先级：文章网页自带摘要。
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

        if node:
            summary = clean_text(
                node.get("content", "")
            )

            if usable_summary(summary):
                return summary

    intro_selectors = [
        ".introtext",
        ".article-intro",
        ".article__intro",
        ".article-introtext",
        ".itemIntroText",
        ".lead",
        ".article-lead",
        "#contentDiv .introtext",
    ]

    for selector in intro_selectors:

        node = soup.select_one(selector)

        if node:
            summary = clean_text(
                node.get_text(" ", strip=True)
            )

            if usable_summary(summary):
                return summary

    return ""


# ============================================================
# 正文提取
# ============================================================

def extract_body_paragraphs(soup):

    selectors = [
        "#contentDiv",
        ".item-page",
        ".article-content",
        ".articleBody",
        ".article-body",
        ".itemFullText",
        "article",
        "main",
    ]

    container = None

    for selector in selectors:

        node = soup.select_one(selector)

        if node:
            if len(clean_text(node.get_text(" ", strip=True))) > 150:
                container = node
                break

    if container is None:
        container = soup.body or soup

    for node in container.select(
        "script, style, nav, header, footer, aside, "
        ".related, .recommend, .share, .breadcrumb, "
        ".pagination, .tags, .social, .advertisement"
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

        seen.add(text)

        if any(word in text for word in [
            "请登录",
            "免费注册",
            "免費註冊",
            "版权所有",
            "RSS订阅",
        ]):
            continue

        paragraphs.append(text)

    return paragraphs


def make_summary_from_body(paragraphs):
    """
    无网页原生摘要、无 RSS 导语时，
    使用正文多个段落形成概括。
    """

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

        last_stop = max(
            summary.rfind("。"),
            summary.rfind("！"),
            summary.rfind("？"),
        )

        if last_stop >= 150:
            summary = summary[:last_stop + 1]

    return summary


# ============================================================
# 单篇文章处理
# ============================================================

def fetch_article(url):

    candidates = [
        make_print_url(url),
        url,
    ]

    for candidate in candidates:

        content = fetch_url(
            candidate,
            "文章页面"
        )

        if content is None:
            continue

        soup = BeautifulSoup(
            content,
            "html.parser"
        )

        if len(clean_text(soup.get_text(" ", strip=True))) < 100:
            continue

        return soup

    return None


def process_item(item, index, total):

    title = item["title"]
    link = item["link"]

    logging.info("-" * 60)
    logging.info(
        "处理新闻 %s/%s：%s",
        index,
        total,
        title
    )

    soup = fetch_article(link)

    summary = ""

    if soup:

        # 1. 网页原生摘要
        summary = extract_native_summary(soup)

        if summary:
            logging.info(
                "摘要来源：文章网页原生摘要"
            )

        # 2. 官方 RSS 原生导语
        if not summary and usable_summary(
            item["rss_summary"],
            title
        ):
            summary = item["rss_summary"]

            logging.info(
                "摘要来源：官方 RSS 导语"
            )

        # 3. 正文多个段落概括
        if not summary:

            paragraphs = extract_body_paragraphs(
                soup
            )

            summary = make_summary_from_body(
                paragraphs
            )

            if summary:
                logging.info(
                    "摘要来源：正文多个段落"
                )

    else:

        logging.warning(
            "文章页面无法访问，尝试使用官方 RSS 导语"
        )

        if usable_summary(
            item["rss_summary"],
            title
        ):
            summary = item["rss_summary"]

    if not summary:
        summary = title

        logging.warning(
            "没有取得有效摘要，暂时使用标题"
        )

    return {
        "title": title,
        "link": link,
        "description": summary,
        "published": item["published"],
    }


# ============================================================
# 生成标准 RSS
# ============================================================

def add_text(parent, tag, value):
    node = ET.SubElement(parent, tag)
    node.text = str(value)
    return node


def write_rss(items):

    rss = ET.Element(
        "rss",
        {"version": "2.0"}
    )

    channel = ET.SubElement(
        rss,
        "channel"
    )

    add_text(
        channel,
        "title",
        "日经中文网 - 官方 RSS 摘要增强版"
    )

    add_text(
        channel,
        "link",
        "https://zh.cn.nikkei.com/"
    )

    add_text(
        channel,
        "description",
        "读取日经中文网官方 RSS，并为新闻条目补充摘要"
    )

    add_text(
        channel,
        "language",
        "zh-TW"
    )

    add_text(
        channel,
        "lastBuildDate",
        format_datetime(datetime.now(timezone.utc))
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
            format_datetime(item["published"])
        )

    tree = ET.ElementTree(rss)

    ET.indent(
        tree,
        space="  "
    )

    tree.write(
        FEED_FILE,
        encoding="utf-8",
        xml_declaration=True
    )

    logging.info("=" * 65)
    logging.info("RSS 生成成功")
    logging.info("新闻数量：%s", len(items))
    logging.info("输出文件：%s", FEED_FILE)
    logging.info("=" * 65)


# ============================================================
# 主程序
# ============================================================

def main():

    logging.info("=" * 65)
    logging.info("日经中文网官方 RSS 摘要增强程序")
    logging.info("方案：官方 RSS + AWS 入口连接")
    logging.info("=" * 65)

    source_items = fetch_official_rss()

    final_items = []

    for index, item in enumerate(source_items, 1):

        try:
            result = process_item(
                item,
                index,
                len(source_items)
            )

            final_items.append(result)

        except Exception:

            logging.exception(
                "单篇新闻处理失败：%s",
                item["title"]
            )

            fallback = item["rss_summary"]

            if not usable_summary(
                fallback,
                item["title"]
            ):
                fallback = item["title"]

            final_items.append({
                "title": item["title"],
                "link": item["link"],
                "description": fallback,
                "published": item["published"],
            })

        time.sleep(REQUEST_DELAY)

    if not final_items:
        raise RuntimeError(
            "没有有效新闻，停止生成 RSS"
        )

    write_rss(final_items)

    logging.info("全部处理完成")


if __name__ == "__main__":
    main()
