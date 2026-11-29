"""出站 HTTP。requests + 一层薄壳。

为什么包一层而不直接给 requests.Response：
扩展真正需要的是 status / text / json() / content 四样，其余（session、
adapter、原始 socket）给了反而容易写出跨请求的隐式状态。这层壳让
「发一个请求拿一个结果」变成唯一姿势。

重试只对幂等方法做。POST 自动重试会在「服务端已处理但响应丢了」的情况下
产生重复副作用——宁可让扩展自己决定要不要重试。
"""

import requests
from requests.adapters import HTTPAdapter

try:
    from urllib3.util.retry import Retry
except ImportError:  # urllib3 2.x 调整了路径
    from urllib3 import Retry

DEFAULT_UA = "Potential/0.3 (Android; +python-requests)"
DEFAULT_TIMEOUT = (5, 15)  # (连接, 读取)


def _default_timeout():
    """读取用户设置；settings 还没 init 时退回内置默认值。"""
    try:
        from . import settings

        if settings.ready():
            read = int(settings.get().get("httpTimeout", DEFAULT_TIMEOUT[1]))
            return (min(DEFAULT_TIMEOUT[0], read), read)
    except (ImportError, TypeError, ValueError):
        pass
    return DEFAULT_TIMEOUT
RETRIES = 2


class Resp:

    __slots__ = ("status", "ok", "text", "content", "headers", "url", "reason", "_r")

    def __init__(self, r: requests.Response):
        self._r = r
        self.status = r.status_code
        self.ok = r.ok
        self.text = r.text
        self.content = r.content
        self.headers = dict(r.headers)
        self.url = r.url
        self.reason = r.reason

    def json(self):
        return self._r.json()

    def raise_for_status(self):
        self._r.raise_for_status()

    def __repr__(self):
        return f"<Resp {self.status} {len(self.content)}B {self.url}>"


class HttpClient:

    def __init__(self, log=None, ua: str = DEFAULT_UA):
        self._log = log
        self.ua = ua
        self._session = requests.Session()
        retry = Retry(
            total=RETRIES,
            connect=RETRIES,
            read=0,               # 读超时不重试，等太久
            backoff_factor=0.4,
            status_forcelist=(500, 502, 503, 504),
            allowed_methods=frozenset(["GET", "HEAD", "OPTIONS"]),
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=8)
        self._session.mount("http://", adapter)
        self._session.mount("https://", adapter)

    def request(self, method: str, url: str, **kwargs) -> Resp:
        headers = dict(kwargs.pop("headers", None) or {})
        headers.setdefault("User-Agent", self.ua)
        timeout = kwargs.pop("timeout", None)
        if timeout is None:
            timeout = _default_timeout()

        if not url.lower().startswith(("http://", "https://")):
            raise ValueError(f"只支持 http/https：{url}")

        try:
            r = self._session.request(
                method.upper(), url, headers=headers, timeout=timeout, **kwargs
            )
        except requests.Timeout:
            if self._log:
                self._log.warn(f"请求超时 {method} {url}")
            raise TimeoutError(f"请求超时（{timeout}）{url}") from None
        except requests.RequestException as e:
            if self._log:
                self._log.warn(f"请求失败 {method} {url} → {type(e).__name__}")
            raise ConnectionError(f"{type(e).__name__}: {e}") from None

        return Resp(r)

    def get(self, url: str, **kwargs) -> Resp:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> Resp:
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs) -> Resp:
        return self.request("PUT", url, **kwargs)

    def delete(self, url: str, **kwargs) -> Resp:
        return self.request("DELETE", url, **kwargs)

    def close(self):
        try:
            self._session.close()
        except Exception:
            pass

    def __repr__(self):
        return f"<HttpClient ua={self.ua[:20]}>"
