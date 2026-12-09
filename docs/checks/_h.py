import hashlib,os
files=["README.md","app/core/public_scope.py","app/core/cache.py","app/core/ratelimit.py","app/api/site.py","app/main.py","alembic/versions/0001_site_public_tables.py","docs/openapi-site.json","docs/checks/pytest-real.log","docs/checks/ac-evidence.log","docs/checks/pytest-fakeredis.log","docs/checks/http-smoke.log","tests/test_request_limits.py"]
for f in files:
    b=open(f,'rb').read()
    print(f, len(b), hashlib.sha256(b).hexdigest()[:16])