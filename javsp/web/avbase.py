"""从 avbase.net 抓取数据

avbase 使用 Next.js，页面数据位于 __NEXT_DATA__ 的 JSON 中。
部分作品（如素人/amateur 系列）的 work_id 带有数字前缀（如 300MIUM-1330），
且没有 prefix，详情页路径为 /works/<work_id>；普通作品为 /works/<prefix>:<work_id>。
"""
import json
import logging
import re
from urllib.parse import urlencode

from javsp.web.base import Request
from javsp.web.exceptions import *
from javsp.datatype import MovieInfo


logger = logging.getLogger(__name__)
base_url = 'https://www.avbase.net'
request = Request()
request.headers['Accept-Language'] = 'ja,en;q=0.8'

_MONTHS = {
    'Jan': '01', 'Feb': '02', 'Mar': '03', 'Apr': '04',
    'May': '05', 'Jun': '06', 'Jul': '07', 'Aug': '08',
    'Sep': '09', 'Oct': '10', 'Nov': '11', 'Dec': '12',
}

# 部分番号在 avbase 收录时带有数字前缀，直接搜索原标题搜不到
_PREFIX_FALLBACKS = {
    'GANA': '200',
    'JAC': '390',
    'MIUM': '300',
    'NTK': '300',
}


def _code_key(code: str) -> str:
    """归一化番号，使 THZA-06 与 THZA-006、300NTK-760 与 NTK-760 视为同一番号。"""
    code = re.sub(r'\s+', '', (code or '')).upper()
    prefix, sep, num = code.rpartition('-')
    if sep and prefix and num.isdigit():
        prefix = re.sub(r'^\d+', '', prefix) or prefix
        return f'{prefix}-{int(num)}'
    m = re.match(r'^([A-Z0-9]*?[A-Z])0*(\d+)$', code)
    if m:
        prefix = re.sub(r'^\d+', '', m.group(1)) or m.group(1)
        return f'{prefix}-{int(m.group(2))}'
    return code


def _extract_next_data(html_text: str):
    if not html_text:
        return None
    m = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        html_text,
        re.S,
    )
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def _parse_release_date(min_date: str):
    if not min_date:
        return None
    m = re.search(r'(\w{3}) (\d{2}) (\d{4})', min_date)
    if not m:
        return min_date[:10]
    return f"{m.group(3)}-{_MONTHS.get(m.group(1), '01')}-{m.group(2)}"


def _item_name(item):
    if isinstance(item, dict):
        return item.get('name')
    return str(item) if item else None


def _fetch_html(url: str, params: dict = None):
    """获取页面 HTML；404 返回 None，其他 HTTP 错误抛出异常。"""
    if params:
        url = f'{url}?{urlencode(params)}'
    resp = request.get(url, delay_raise=True)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    resp.encoding = 'utf-8'
    return resp.text


def _get_next_data(url: str, params: dict = None):
    return _extract_next_data(_fetch_html(url, params))


def _search_work(code: str):
    """在 avbase 搜索番号，返回搜索结果中的 work 摘要；未找到时抛出 MovieNotFoundError。"""
    candidates = [code]
    compact = code.replace('-', '')
    if compact != code:
        candidates.append(compact)
    prefix, sep, num = code.rpartition('-')
    if sep and prefix and num.isdigit() and prefix.upper() in _PREFIX_FALLBACKS:
        prefixed = _PREFIX_FALLBACKS[prefix.upper()] + code
        if prefixed not in candidates:
            candidates.insert(1, prefixed)

    qk = _code_key(code)
    ambiguous = []
    for query in candidates:
        data = _get_next_data(f'{base_url}/works', {'q': query})
        works = ((data or {}).get('props') or {}).get('pageProps', {}).get('works') or []
        if not works:
            continue
        exact = [w for w in works if _code_key(w.get('work_id') or '') == qk]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            raise MovieDuplicateError(__name__, code, len(exact))
        if len(works) == 1:
            return works[0]
        ambiguous = works
    if ambiguous:
        candidates_text = ', '.join(
            f"{w.get('prefix')}:{w.get('work_id')}" for w in ambiguous[:8]
        )
        logger.debug(f"avbase: '{code}' 搜索结果不唯一: {candidates_text}")
    raise MovieNotFoundError(__name__, code)


def parse_data(movie: MovieInfo):
    """从 avbase 抓取并解析指定番号的数据

    Args:
        movie (MovieInfo): 要解析的影片信息，解析后的信息直接更新到此变量内
    """
    code = (movie.dvdid or '').strip().upper()
    if not code:
        raise MovieNotFoundError(__name__, movie.dvdid)

    summary = _search_work(code)
    work_id = summary.get('work_id')
    if not work_id:
        raise MovieNotFoundError(__name__, code)
    prefix = summary.get('prefix')
    slug = f'{prefix}:{work_id}' if prefix else work_id
    url = f'{base_url}/works/{slug}'
    data = _get_next_data(url)
    work = ((data or {}).get('props') or {}).get('pageProps', {}).get('work')
    if not work:
        raise MovieNotFoundError(__name__, code)

    products = work.get('products') or []
    product = next(
        (p for p in products if p.get('image_url')),
        products[0] if products else {},
    )
    item_info = product.get('iteminfo') or {}

    # actress, actress_pics
    actress, actress_pics = [], {}
    for cast in work.get('casts') or []:
        actor = (cast or {}).get('actor') or {}
        name = actor.get('name')
        if not name:
            continue
        actress.append(name)
        image_url = actor.get('image_url')
        if image_url:
            actress_pics[name] = image_url

    # genre
    genre = [
        g for g in (_item_name(x) for x in work.get('genres') or []) if g
    ]

    # preview_pics
    preview_pics = []
    for sample in product.get('sample_image_urls') or []:
        if isinstance(sample, dict):
            pic = sample.get('l') or sample.get('s')
            if pic:
                preview_pics.append(pic)
        elif isinstance(sample, str) and sample:
            preview_pics.append(sample)

    # 更新 movie 属性
    movie.url = url
    movie.title = work.get('title')
    movie.cover = product.get('image_url')
    movie.publish_date = _parse_release_date(work.get('min_date') or '')
    volume = item_info.get('volume')
    movie.duration = str(int(volume)) if str(volume or '').isdigit() else None
    movie.director = item_info.get('director') or None
    movie.producer = _item_name(product.get('maker'))
    movie.publisher = _item_name(product.get('label'))
    movie.serial = _item_name(product.get('series'))
    movie.genre = genre
    movie.actress = actress
    movie.actress_pics = actress_pics
    movie.preview_pics = preview_pics
    # 保留原始番号（movie.dvdid），避免 300MIUM-1330 之类的站点番号改变本地命名


if __name__ == '__main__':
    import pretty_errors
    pretty_errors.configure(display_link=True)
    logger.root.handlers[1].level = logging.DEBUG

    movie = MovieInfo('FNS-280')
    try:
        parse_data(movie)
        print(movie)
    except CrawlerError as e:
        logger.error(e, exc_info=1)
