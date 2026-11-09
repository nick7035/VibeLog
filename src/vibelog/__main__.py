"""`python -m vibelog`: Smart App Control이 uv의 vibelog.exe를 막을 때 쓰는 진입점."""

from vibelog.cli import app

app(prog_name="vibelog")
