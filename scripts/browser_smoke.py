"""Optional Playwright smoke test against an isolated running staging instance."""
import argparse, os
from playwright.sync_api import sync_playwright

p = argparse.ArgumentParser()
p.add_argument('--base', default='http://127.0.0.1:18080')
p.add_argument('--chromium', default=None)
p.add_argument('--provision', action='store_true', help='Create a disposable HR account on isolated staging only')
a = p.parse_args()
if a.provision:
    import secrets, httpx
    if a.base != 'http://app:8000':
        raise SystemExit('Provisioning is restricted to the isolated Compose app')
    password = os.environ['ADMIN_PASSWORD']
    hr_password = secrets.token_urlsafe(24) + 'Aa1!'
    with httpx.Client(base_url=a.base) as client:
        r = client.post('/api/login', json={'username':'admin','password':password}); r.raise_for_status()
        r = client.post('/api/users', json={'username':'browser-hr','password':hr_password,'role':'hr','email':'browser-hr@example.invalid'}); r.raise_for_status()
        link = r.json().get('link')
        if not link:
            raise RuntimeError('Expected local activation link')
        from urllib.parse import urlsplit
        u = urlsplit(link)
        from urllib.parse import parse_qs
        token = parse_qs(u.query)['token'][0]
        r = client.post('/api/verify/confirm', json={'token':token,'password':hr_password}); r.raise_for_status()
    os.environ.update(STAGING_ADMIN_USERNAME='admin', STAGING_ADMIN_PASSWORD=password, STAGING_HR_USERNAME='browser-hr', STAGING_HR_PASSWORD=hr_password, REQUIRE_AUTH_BROWSER='1')
if a.base == 'http://app:8000':
    import socket
    a.base = 'http://' + socket.gethostbyname('app') + ':8000'
    print('BROWSER_BASE=' + a.base, flush=True)

with sync_playwright() as pw:
    browser = pw.chromium.launch(
        executable_path=a.chromium,
        timeout=15000,
        args=[
            "--disable-features=HttpsUpgrades,HttpsFirstModeV2,HttpsFirstBalancedModeAutoEnable"
        ] if a.base == "http://app:8000" else []
    )
    try:
        for width, height in [(1440, 900), (390, 844)]:
            page = browser.new_page(viewport={'width': width, 'height': height})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            for path in ['/', '/privacy.html', '/register.html']:
                response = page.goto(a.base.rstrip('/') + path, timeout=15000)
                assert response and response.ok, path
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 2'), (path, width)
                assert not errors, (path, errors)
            for role in ('ADMIN', 'HR'):
                username=os.getenv(f'STAGING_{role}_USERNAME')
                password=os.getenv(f'STAGING_{role}_PASSWORD')
                if not username or not password:
                    if os.getenv('REQUIRE_AUTH_BROWSER') == '1':
                        raise RuntimeError(f'Missing disposable {role} credentials')
                    continue
                page.goto(a.base.rstrip('/') + '/')
                page.locator('#un').fill(username)
                page.locator('#pw').fill(password)
                page.locator('#btnLogin').click()
                page.locator('#login').wait_for(state='hidden', timeout=15000)
                assert page.request.get(a.base.rstrip('/')+'/api/vacancies').ok
                users=page.request.get(a.base.rstrip('/')+'/api/users')
                assert users.status == (200 if role=='ADMIN' else 403)
                if a.provision:
                    backup_button = page.locator('#btnBackup')
                    backup_status = page.request.get(
                        a.base.rstrip('/') + '/api/backup/status'
                    )

                    if role == 'ADMIN':
                        if width < 600 and not backup_button.is_visible():
                            page.locator('#sideToggle').click()

                        backup_button.wait_for(
                            state='visible', timeout=15000
                        )
                        assert backup_status.status == 200

                        backup_button.scroll_into_view_if_needed()
                        backup_button.click()

                        page.locator('#backupCreateBtn').wait_for(
                            state='visible', timeout=15000
                        )

                        assert page.locator('#backupRefreshBtn').is_visible()
                        assert page.locator('#backupRetryBtn').is_disabled()

                        page.once('dialog', lambda dialog: dialog.accept())

                        with page.expect_response(
                            lambda r: r.url.endswith('/api/backup/run')
                            and r.request.method == 'POST',
                            timeout=60000,
                        ) as response:
                            page.locator('#backupCreateBtn').click()

                        assert response.value.status == 200

                        page.locator(
                            '#modal a[href^="/api/backup/download/"]'
                        ).first.wait_for(state='visible', timeout=15000)

                        href = page.locator(
                            '#modal a[href^="/api/backup/download/"]'
                        ).first.get_attribute('href')

                        download = page.request.get(
                            a.base.rstrip('/') + href
                        )
                        assert download.status == 200
                        assert download.headers.get('cache-control') == 'no-store'

                        page.locator('#backupRefreshBtn').click()

                        page.locator('#backupCreateBtn').wait_for(
                            state='visible', timeout=15000
                        )

                        assert not errors, (role, width, errors)

                        page.locator('#modal').get_by_role(
                            'button', name='Bağla', exact=True
                        ).click()

                        print(f'ADMIN_BACKUP_UI_{width}=OK', flush=True)

                    else:
                        backup_button.wait_for(
                            state='hidden', timeout=15000
                        )
                        assert backup_status.status == 403

                        denied = page.request.post(
                            a.base.rstrip('/') + '/api/backup/oracle/retry'
                        )
                        assert denied.status == 403

                        print(f'HR_BACKUP_PROTECTION_{width}=OK', flush=True)

                for view in ('dash','list','board','interviews','reports'):
                    page.locator(f'[data-view="{view}"]').evaluate('(el) => el.click()')
                    page.wait_for_timeout(250)
                    assert not errors, (role, view, errors)
                page.locator('#btnLogout').evaluate('(el) => el.click()')
                page.locator('#login').wait_for(state='visible')
            page.close()
    finally:
        browser.close()
print('Browser smoke passed for supplied accounts; missing optional accounts were skipped.')
