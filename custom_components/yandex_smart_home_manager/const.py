"""Constants for the read-only inventory."""

DOMAIN = "yandex_smart_home_manager"
VERSION = "0.1.0"
SOURCE_STATION = "station_cache"
SOURCE_OAUTH = "official_api"
STATION = "yandex_station"
STATION_VERSIONS = frozenset({"3.22.2"})
STATION_BUILD = "3.22.2"
INFO_URL = "https://api.iot.yandex.net/v1.0/user/info"
AUTHORIZE_URL = "https://oauth.yandex.ru/authorize"
TOKEN_URL = "https://oauth.yandex.ru/token"
OAUTH_SCOPE = "iot:view"
MAX_BODY_BYTES = 6 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_ROWS = 5_000
MAX_PAGES = 10
MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 50
MIN_REFRESH_SECONDS = 120
AUTO_REFRESH_SECONDS = 20 * 60
FRESH_SECONDS = 30 * 60
CACHE_SECONDS = 7 * 24 * 60 * 60
