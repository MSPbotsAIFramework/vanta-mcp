"""Use shared HTTP pools without sharing server-issued cookies across connections."""

from http.cookiejar import CookieJar, DefaultCookiePolicy


class RejectCookies(DefaultCookiePolicy):
    def set_ok(self, cookie, request):
        return False

    def return_ok(self, cookie, request):
        return False


def no_cookies():
    return CookieJar(policy=RejectCookies())
