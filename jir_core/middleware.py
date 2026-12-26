class JirInstallMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from jir_core.dashboard_auth import WEAK_LOCAL_KEYS, request_has_service_key
        import os
        from django.conf import settings

        try:
            from saas.models import SystemConfig

            config = SystemConfig.objects.first()
            if config:
                request.jir_installed = bool(config.is_installed)
                raw_key = str(config.jir_local_key or '').strip()
                if not raw_key or raw_key in WEAK_LOCAL_KEYS:
                    raw_key = (getattr(settings, 'JIR_LOCAL_KEY', None) or os.getenv('JIR_LOCAL_KEY') or '').strip()
                request.jir_local_key = raw_key if raw_key and raw_key not in WEAK_LOCAL_KEYS else None
                request.instance_id = str(config.instance_id) if config.instance_id else None
            else:
                request.jir_installed = False
                raw_key = (getattr(settings, 'JIR_LOCAL_KEY', None) or os.getenv('JIR_LOCAL_KEY') or '').strip()
                request.jir_local_key = raw_key if raw_key and raw_key not in WEAK_LOCAL_KEYS else None
                request.instance_id = None
        except Exception:
            request.jir_installed = True
            request.jir_local_key = None
            request.instance_id = None

        is_logged_in = request.session.get('is_logged_in', False)

        protected_paths = [
            '/mail-panel/', '/webmail/', '/dashboard/', '/domains/',
            '/accounts/', '/containers/', '/backups/', '/logs/',
            '/settings/', '/repair/',
        ]
        auth_paths = [
            '/login/', '/webmail/login/', '/webmail/assets/', '/setup/',
            '/logout/', '/webmail/logout/', '/yetkisiz/',
            '/static/',
            '/api/health', '/api/login', '/api/test-db', '/api/setup-complete',
            '/api/installer/',
        ]

        path = request.path

        # CSRF muafiyeti: yalnızca kurulum tamamlanmadan /api/installer/ veya
        # geçerli X-JIR-Local-Key servis başlığı taşıyan makine-makine istekleri.
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            if path.startswith('/api/installer/') and not getattr(request, 'jir_installed', False):
                request._dont_enforce_csrf_checks = True
            elif path.startswith('/api/') and request_has_service_key(request):
                request._dont_enforce_csrf_checks = True

        if not is_logged_in:
            if not any(path.startswith(auth) for auth in auth_paths):
                for protected in protected_paths:
                    if path.startswith(protected):
                        from django.shortcuts import redirect
                        if path.startswith('/webmail/'):
                            return redirect('webmail:login')
                        return redirect('login')
        else:
            # Giriş yapmış webmail kullanıcısı mail sunucusu paneline erişemez
            from jir_core.dashboard_auth import session_has_panel_access
            from jir_core.permissions import is_panel_path

            if is_panel_path(path) and not session_has_panel_access(request):
                from django.shortcuts import render
                return render(request, 'pages/forbidden.html', {
                    'role_display': request.session.get('role_display', ''),
                }, status=403)

        response = self.get_response(request)
        return response
