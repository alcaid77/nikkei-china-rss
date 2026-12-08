
import requests
import logging
import re
from bs4 import BeautifulSoup
from urllib.parse import urlparse

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

URLS = [
    "https://cn.nikkei.com/",
    "https://cn.nikkei.com/china/ceconomy.html",
    "https://zh.cn.nikkei.com/",
    "https://zh.cn.nikkei.com/china/ceconomy.html",
    "https://zh.cn.nikkei.com/china.html",
]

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
    "Accept-Language": "zh-CN,zh-TW;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Referer": "https://www.google.com/",
}

IMPORTANT_HEADERS = [
    "server",
    "via",
    "location",
    "content-type",
    "content-length",
    "x-cache",
    "x-served-by",
    "x-request-id",
    "cf-ray",
    "set-cookie",
    "retry-after",
    "akamai-grn",
    "x-akamai-transformed",
]

def clean_text(value):
    if not value:
        return ""
    return re.sub(r"\s+", " ", value).strip()

def diagnose(url):
    logging.info("=" * 75)
    logging.info("诊断网址：%s", url)

    try:
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=30,
            allow_redirects=True
        )

        logging.info("HTTP 状态码：%s", response.status_code)
        logging.info("响应字节数：%s", len(response.content))
        logging.info("最终网址：%s", response.url)
        logging.info("响应编码：%s", response.encoding)
        logging.info("实际编码：%s", response.apparent_encoding)

        logging.info("--- 跳转记录 ---")
        if response.history:
            for index, item in enumerate(response.history, 1):
                logging.info(
                    "第 %s 次跳转：%s -> %s | 状态：%s",
                    index,
                    item.url,
                    item.headers.get("Location", ""),
                    item.status_code
                )
        else:
            logging.info("没有发生跳转")

        logging.info("--- 关键响应头 ---")
        for key in IMPORTANT_HEADERS:
            value = response.headers.get(key)
            if value:
                # 不打印 Cookie 的实际值，避免泄露会话信息
                if key.lower() == "set-cookie":
                    value = "[存在 Cookie，具体内容已隐藏]"
                logging.info("%s: %s", key, value)

        response.encoding = response.apparent_encoding or "utf-8"
        html = response.text

        soup = BeautifulSoup(html, "html.parser")

        logging.info("--- 网页标题 ---")
        logging.info("%s", clean_text(
            soup.title.get_text(" ", strip=True) if soup.title else "没有找到 title"
        ))

        logging.info("--- 页面描述 ---")
        description = soup.find(
            "meta",
            attrs={"name": re.compile("^description$", re.I)}
        )
        if description:
            logging.info(
                "%s",
                clean_text(description.get("content", ""))
            )
        else:
            logging.info("没有找到 description")

        logging.info("--- 页面关键词检测 ---")
        keywords = [
            "captcha", "challenge", "access denied",
            "forbidden", "verify", "verification",
            "robot", "bot", "blocked", "security",
            "验证", "验证码", "机器人", "访问拒绝",
            "安全检查", "请求异常", "访问受限"
        ]

        lower_html = html.lower()
        found = [word for word in keywords if word.lower() in lower_html]
        logging.info("检测到的关键词：%s", found if found else "未发现")

        logging.info("--- 页面可见正文前 1500 字 ---")
        for text in [clean_text(soup.get_text(" ", strip=True))[:1500]]:
            logging.info("%s", text if text else "没有提取到正文")

        logging.info("--- HTML 源码前 2000 字 ---")
        preview = html[:2000]
        # 避免日志被超长连续字符串刷屏
        preview = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", preview)
        logging.info("%s", preview)

        logging.info("--- 页面内容判断 ---")
        if response.status_code == 202:
            logging.warning(
                "返回 HTTP 202。需要结合标题和正文判断是否为验证页或访问控制页面。"
            )
        elif response.status_code == 403:
            logging.warning("返回 HTTP 403，服务器拒绝访问。")
        elif response.status_code >= 400:
            logging.warning("服务器返回错误状态码。")
        else:
            logging.info("HTTP 状态正常，请进一步检查正文是否包含新闻内容。")

    except requests.RequestException as error:
        logging.exception("请求失败：%s", error)

def main():
    logging.info("开始日经中文网访问诊断")
    logging.info("本程序只诊断网页，不读取官方 RSS，不生成 feed.xml")
    for url in URLS:
        diagnose(url)

    logging.info("=" * 75)
    logging.info("诊断结束。请查看上方每个网址的标题、正文和响应头。")

if __name__ == "__main__":
    main()
