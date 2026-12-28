"""Custom allauth adapter for CodeChronicle."""

from urllib.parse import urlencode

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.utils import get_next_redirect_url

_POST_VERIFY_NEXT_SESSION_KEY = "cc_post_verify_next"


class AccountAdapter(DefaultAccountAdapter):
    def get_password_change_redirect_url(self, request):
        return "/settings/#account"

    def respond_email_verification_sent(self, request, user):
        # Preserve safe ?next= across mandatory email confirmation so a buyer
        # who signed up from /pricing/ returns there after confirming & logging in.
        next_url = get_next_redirect_url(request)
        if next_url and self.is_safe_url(next_url):
            request.session[_POST_VERIFY_NEXT_SESSION_KEY] = next_url
        return super().respond_email_verification_sent(request, user)

    def get_email_verification_redirect_url(self, email_address):
        next_url = self.request.session.pop(_POST_VERIFY_NEXT_SESSION_KEY, None)
        if isinstance(next_url, str) and next_url and self.is_safe_url(next_url):
            if self.request.user.is_authenticated:
                return next_url
            base_url = super().get_email_verification_redirect_url(email_address)
            sep = "&" if "?" in base_url else "?"
            return f"{base_url}{sep}{urlencode({'next': next_url})}"
        return super().get_email_verification_redirect_url(email_address)
