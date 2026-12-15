"""Owner-only staging settings, copied from an existing single-line dotenv source."""
import argparse
import getpass
import os
import re
import secrets
from pathlib import Path

parser=argparse.ArgumentParser()
parser.add_argument("source",type=Path)
parser.add_argument("output",type=Path)
args=parser.parse_args()
if args.output.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
    raise SystemExit("Keep the private settings outside the build context")
keys=set("GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET MS_CLIENT_ID MS_CLIENT_SECRET MS_TENANT SMTP_HOST SMTP_PORT SMTP_SECURITY SMTP_USER SMTP_PASSWORD MAIL_FROM AZURE_DI_ENDPOINT AZURE_DI_KEY GEMINI_API_KEY".split())
entries=[]
for line in args.source.read_text().splitlines():
    match=re.fullmatch(r"(?:export\s+)?([A-Z][A-Z_0-9]*)=(.*)",line.strip())
    if match and match[1] in keys:
        # Preserve Compose dotenv quoting. Reject multi-line strings and variable indirection.
        value=match[2].strip()
        if (value.startswith(('"',"'")) and not value.endswith(value[0])) or "${" in value:
            raise SystemExit("Set single-line literal staging value privately for "+match[1])
        entries.append(match[1]+"="+value)
mail=input("Təsdiqlənmiş test alıcısı: ").strip()
if not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",mail):
    raise SystemExit("Email formatı yanlışdır")
pw=getpass.getpass("Yeni staging admin parolu (ən az 16 simvol): ")
if len(pw)<16 or not pw.isascii() or not pw.isprintable() or any(ch in pw for ch in "'\\"):
    raise SystemExit("Ən az 16 çap olunan ASCII simvolu seçin. Tək dırnaq və əks çəp xətt daxil etməyin.")
entries += ["STAGE_ADMIN_PASSWORD='"+pw+"'","STAGE_SECRET_KEY="+secrets.token_hex(32),
            "ATS_TEST_RECIPIENT="+mail,"ATS_TEST_SPEND_APPROVED=0"]
with os.fdopen(os.open(args.output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as out:
    out.write("\n".join(entries)+"\n")
print("Staging parametrləri ayrıca saxlandı.")
