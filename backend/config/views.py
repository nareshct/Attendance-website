import hmac
import logging

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.management import call_command
from django.core.validators import validate_email
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from audit.services import log_action

from .authentication import AuthTokenAuthentication
from .models import AuthToken
from .permissions import IsAdmin
from .throttling import ChangePasswordRateThrottle, LoginRateThrottle, PasswordResetRateThrottle

logger = logging.getLogger(__name__)


def resolve_identity(user):
    """(role, display_name) for a user account. Checked in this order because an
    account is expected to have at most one of these linked profiles — 'admin' is
    the fallback for every other authenticated account (unchanged from before
    'client' existed: any non-trainer account was always called 'admin').

    An admin has no separate profile model to carry a name (unlike Trainer.name/
    Client.company_name), so it falls back to User.first_name (see UpdateNameView)
    and finally the username itself if that was never set.
    """
    if hasattr(user, 'trainer'):
        return 'trainer', user.trainer.name
    if hasattr(user, 'client'):
        return 'client', user.client.company_name
    return 'admin', user.first_name or user.username


class LoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [LoginRateThrottle]

    def post(self, request):
        username = request.data.get('username')
        password = request.data.get('password')
        user = authenticate(request, username=username, password=password)
        if user is None:
            return Response({'detail': 'Invalid credentials.'}, status=status.HTTP_401_UNAUTHORIZED)

        # A fresh token per login, not get_or_create — each device/browser gets its own
        # row (see AuthToken's docstring) so they don't share one key and can't knock
        # each other's sessions out.
        token = AuthToken.objects.create(user=user)
        role, name = resolve_identity(user)
        log_action(user, 'login', name, role)
        return Response({
            'token': token.key,
            'user_id': user.id,
            'username': user.username,
            'name': name,
            'is_staff': user.is_staff,
            'role': role,
        })


class LogoutView(APIView):
    authentication_classes = [AuthTokenAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        # Only the token this specific request authenticated with — not every token
        # the user has (see AuthToken's docstring) — so signing out on one device
        # leaves other devices' sessions alone.
        request.auth.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ChangePasswordView(APIView):
    authentication_classes = [AuthTokenAuthentication]
    permission_classes = [IsAuthenticated]
    throttle_classes = [ChangePasswordRateThrottle]

    def post(self, request):
        current_password = request.data.get('current_password')
        new_password = request.data.get('new_password')

        if not current_password or not new_password:
            return Response(
                {'detail': 'current_password and new_password are required.'}, status=status.HTTP_400_BAD_REQUEST
            )
        if not request.user.check_password(current_password):
            return Response({'detail': 'Current password is incorrect.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            validate_password(new_password, user=request.user)
        except ValidationError as exc:
            return Response({'detail': ' '.join(exc.messages)}, status=status.HTTP_400_BAD_REQUEST)

        request.user.set_password(new_password)
        request.user.save(update_fields=['password'])
        # Rotate every token for this user, including this request's own — a password
        # change is a deliberate "sign out everywhere" moment (compromised password,
        # etc.), unlike a plain login/logout which now only ever touches one device's
        # token (see AuthToken's docstring). The new token is handed back so the
        # frontend can swap it in place for *this* device.
        AuthToken.objects.filter(user=request.user).delete()
        token = AuthToken.objects.create(user=request.user)
        _, name = resolve_identity(request.user)
        log_action(request.user, 'password_change', name)
        return Response({'token': token.key})


class MeView(APIView):
    """The logged-in user's own basic profile — mainly so a settings page can
    show/edit the email address a password-reset link would go to, without
    relying on the (possibly stale) copy cached in the frontend from login.
    """

    authentication_classes = [AuthTokenAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        role, name = resolve_identity(user)
        return Response({
            'username': user.username,
            'email': user.email,
            'name': name,
            'is_staff': user.is_staff,
            'role': role,
        })


class UpdateEmailView(APIView):
    """Lets a logged-in user set their own recovery email — this has to be
    done proactively, while still logged in, since it's exactly what a
    password-reset request needs and there's no other way to add it later.

    Requires re-entering the current password, and notifies the *old* address
    (if one was set) that this happened — without either, anyone who
    transiently holds a valid token (a shared device, a leaked/logged token)
    could silently repoint recovery email to themselves and use the ordinary
    "forgot password" flow for a permanent takeover, with no signal to the
    real account owner that anything happened.
    """

    authentication_classes = [AuthTokenAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        current_password = request.data.get('current_password')
        if not current_password or not request.user.check_password(current_password):
            return Response({'detail': 'Current password is incorrect.'}, status=status.HTTP_400_BAD_REQUEST)

        email = (request.data.get('email') or '').strip()
        if not email:
            return Response({'detail': 'Email is required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            validate_email(email)
        except ValidationError:
            return Response({'detail': 'Enter a valid email address.'}, status=status.HTTP_400_BAD_REQUEST)

        old_email = request.user.email
        request.user.email = email
        request.user.save(update_fields=['email'])

        if old_email and old_email != email:
            try:
                send_mail(
                    subject='Apex Binary: Your account recovery email was changed',
                    message=(
                        f'The recovery email on your Apex Binary account was just changed from this '
                        f'address to {email}.\n\n'
                        "If you made this change, no action is needed. If you didn't, your account "
                        'may be compromised — contact an admin immediately.'
                    ),
                    from_email=settings.DEFAULT_FROM_EMAIL,
                    recipient_list=[old_email],
                )
            except Exception:
                # Best-effort notice — the email change itself already succeeded and
                # must not be undone just because this notice failed to send.
                logger.exception('Old-email change notice failed to send to %s', old_email)
        return Response({'email': request.user.email})


class UpdateNameView(APIView):
    """Lets an admin set their own display name — the only role without a
    separate profile model (Trainer.name/Client.company_name already cover
    the other two), so User.first_name is repurposed as a single display-name
    field rather than splitting first/last. Admin-only: a trainer/client's
    name is only ever changed by an admin editing their profile, not
    self-service, to keep it in sync with the one canonical copy.
    """

    authentication_classes = [AuthTokenAuthentication]
    permission_classes = [IsAdmin]

    def post(self, request):
        name = (request.data.get('name') or '').strip()
        if not name:
            return Response({'detail': 'Name is required.'}, status=status.HTTP_400_BAD_REQUEST)

        request.user.first_name = name
        request.user.save(update_fields=['first_name'])
        return Response({'name': request.user.first_name})


class PasswordResetRequestView(APIView):
    """Step 1 of "forgot password": emails a reset link if the username exists
    and has an email on file (see UpdateEmailView). Always responds the same
    way regardless of whether anything actually matched, so this endpoint
    can't be used to check which usernames exist.
    """

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [PasswordResetRateThrottle]

    GENERIC_MESSAGE = 'If that account exists and has an email on file, a reset link has been sent to it.'

    def post(self, request):
        username = (request.data.get('username') or '').strip()
        User = get_user_model()
        user = User.objects.filter(username=username).first()

        if user is not None and user.email:
            uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            reset_url = f'{settings.FRONTEND_URL}/reset-password/{uidb64}/{token}/'
            send_mail(
                subject='Apex Binary: Reset your password',
                message=(
                    f'A password reset was requested for the "{username}" account.\n\n'
                    f'Reset it here (this link expires in 15 minutes):\n{reset_url}\n\n'
                    "If you didn't request this, you can safely ignore this email."
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[user.email],
            )

        return Response({'detail': self.GENERIC_MESSAGE})


class PasswordResetConfirmView(APIView):
    """Step 2 of "forgot password": exchanges the uid+token from the emailed
    link for a new password. The token is time-limited and single-use by
    design (django's default_token_generator invalidates it once the password
    it was issued for actually changes).
    """

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [PasswordResetRateThrottle]

    def post(self, request):
        uidb64 = request.data.get('uid')
        token = request.data.get('token')
        new_password = request.data.get('new_password')

        if not uidb64 or not token or not new_password:
            return Response(
                {'detail': 'uid, token, and new_password are required.'}, status=status.HTTP_400_BAD_REQUEST
            )

        User = get_user_model()
        try:
            user = User.objects.get(pk=force_str(urlsafe_base64_decode(uidb64)))
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            return Response({'detail': 'This reset link is invalid.'}, status=status.HTTP_400_BAD_REQUEST)

        if not default_token_generator.check_token(user, token):
            return Response(
                {'detail': 'This reset link is invalid or has expired. Request a new one.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            validate_password(new_password, user=user)
        except ValidationError as exc:
            return Response({'detail': ' '.join(exc.messages)}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(new_password)
        user.save(update_fields=['password'])
        # Invalidate every session (every device's token) that was active before this
        # reset — the whole point of "forgot password" is often that access needs
        # cutting off, not just that the user forgot the old value. The user is
        # anonymous at this point (this is the emailed-link flow, not a logged-in
        # change), so unlike ChangePasswordView there's no "current request's own
        # token" to preserve — they'll get a fresh one on login.
        AuthToken.objects.filter(user=user).delete()
        _, name = resolve_identity(user)
        log_action(user, 'password_reset', name)
        return Response(status=status.HTTP_204_NO_CONTENT)


class SearchView(APIView):
    """Admin-facing: one search box across students, trainers, and clients —
    the three record types that otherwise each need their own list page to
    find someone on. Results are capped per category to keep it fast and
    dropdown-sized rather than a full results page.
    """

    permission_classes = [IsAdmin]
    RESULTS_PER_CATEGORY = 8

    def get(self, request):
        # Imported here, not at module level, purely to keep config — the
        # app auth/site-wide utilities live in — from taking a hard import
        # dependency on every domain app just for this one endpoint.
        from clients.models import Client
        from students.models import Student
        from trainers.models import Trainer

        query = (request.query_params.get('q') or '').strip()
        if len(query) < 2:
            return Response([])

        results = []
        for student in Student.objects.filter(
            Q(name__icontains=query) | Q(student_id__icontains=query)
        )[: self.RESULTS_PER_CATEGORY]:
            results.append({
                'type': 'student',
                'id': student.id,
                'label': student.name,
                'sublabel': f'{student.student_id} · {student.source_type}',
            })

        for trainer in Trainer.objects.filter(
            Q(name__icontains=query) | Q(trainer_id__icontains=query)
        )[: self.RESULTS_PER_CATEGORY]:
            results.append({
                'type': 'trainer',
                'id': trainer.id,
                'label': trainer.name,
                'sublabel': trainer.trainer_id,
            })

        for client in Client.objects.filter(company_name__icontains=query)[: self.RESULTS_PER_CATEGORY]:
            results.append({
                'type': 'client',
                'id': client.id,
                'label': client.company_name,
                'sublabel': client.phone,
            })

        return Response(results)


def serve_spa(request, path=''):
    """Catch-all for anything not matched by master/, api/, or media/ above — React
    Router handles routing client-side, but a *direct* hit on a sub-route (a
    password-reset email link, a bookmark, a page refresh) is a real HTTP request
    for that path, which has to resolve to the same index.html for the SPA to even
    load and take over routing. WhiteNoise (WHITENOISE_ROOT, see settings.py)
    already serves this directly for "/" and falls through to here for every other
    path, so this is mainly the deep-link case.
    """
    index_path = settings.FRONTEND_DIST / 'index.html'
    if not index_path.exists():
        raise Http404('Frontend build not found — run `npm run build` in frontend/.')
    return FileResponse(open(index_path, 'rb'), content_type='text/html')


# Commands safe to expose through the token-gated endpoint below — deliberately an
# allowlist, not arbitrary call_command(), since this endpoint has no auth beyond
# the token. See CRON_TOKEN in settings.py and backend/README-DEPLOY-PYTHONANYWHERE.md.
CRON_ALLOWED_COMMANDS = {
    'send_admin_digest',
    'auto_archive_completed_students',
    'backup_database',
    'backup_files',
}


def run_cron_task(request, token, command):
    """PythonAnywhere's free tier has no scheduled-task feature, so an external
    cron service (e.g. cron-job.org) hits this URL instead. Wrong/missing token or
    an unrecognized command both 404 — same response either way, so a guess doesn't
    learn anything about which part was wrong.
    """
    if not settings.CRON_TOKEN or not hmac.compare_digest(token, settings.CRON_TOKEN):
        raise Http404()
    if command not in CRON_ALLOWED_COMMANDS:
        raise Http404()
    call_command(command)
    return HttpResponse('ok')
