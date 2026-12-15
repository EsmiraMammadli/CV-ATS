"""Bacarıq sinonim lüğəti və deterministik uyğunluq (hibrid skorinq üçün).

Məqsəd: "JS" = "JavaScript", "Postgres" = "PostgreSQL" kimi eyni şeyləri kodla tanımaq, ki, balın bir hissəsi
modelin əhvalından asılı olmasın və hər ballın izahı yoxlana bilsin.

Qaydalar:
- Meyarın ADINDA lüğətdəki bacarıq varsa, tələb olunan bacarıqlar onlardır. Adda yoxdursa, təsvirdəkilər götürülür
  (təsvirdəkilər nümunə sayılır, ona görə onların yarısının tapılması kifayətdir).
- Namizədin bacarıqlar, təcrübə, layihə və sertifikat sahələrində axtarılır (ad, email, telefon heç vaxt buraya düşmür).
- "parents": Django bilən Python-u da bilir, PostgreSQL bilən SQL-i bilir. Tərsi doğru deyil
  (SQL bilmək PostgreSQL bilmək demək deyil).
- Bacarığın CV-də ÇƏKİLMƏSİ səviyyəni göstərmir. Səviyyəni model qiymətləndirir, bu modul yalnız varlığı yoxlayır.
"""
import math
import re
import unicodedata

# canonical_id: (göstərilən ad, [sinonimlər], [parent id-lər])
_SKILLS: dict[str, tuple[str, list[str], list[str]]] = {
    # --- proqramlaşdırma dilləri
    "python": ("Python", ["python", "python3", "python 3"], []),
    "java": ("Java", ["java", "java se", "java ee", "j2ee"], []),
    "javascript": ("JavaScript", ["javascript", "js", "ecmascript", "es6", "es2015", "java script", "vanilla js"], []),
    "typescript": ("TypeScript", ["typescript", "ts"], ["javascript"]),
    "c": ("C", ["c programming", "c language", "ansi c"], []),
    "cpp": ("C++", ["c++", "cpp"], ["c"]),
    "csharp": ("C#", ["c#", "c sharp", "csharp"], []),
    "go": ("Go", ["golang", "go lang"], []),
    "rust": ("Rust", ["rust"], []),
    "php": ("PHP", ["php"], []),
    "ruby": ("Ruby", ["ruby", "ruby on rails", "rails"], []),
    "swift": ("Swift", ["swiftui", "swift programming", "swift developer", "ios swift"], []),
    "kotlin": ("Kotlin", ["kotlin"], []),
    "scala": ("Scala", ["scala"], []),
    "dart": ("Dart", ["dart"], []),
    "r": ("R", ["r language", "r programming", "rstudio", "r studio"], []),
    "matlab": ("MATLAB", ["matlab"], []),
    "bash": ("Bash", ["bash", "shell scripting", "shell script", "bash scripting"], []),
    "powershell": ("PowerShell", ["powershell"], []),
    # --- verilənlər bazası
    "sql": ("SQL", ["sql", "structured query language"], []),
    "postgresql": ("PostgreSQL", ["postgresql", "postgres", "psql"], ["sql"]),
    "mysql": ("MySQL", ["mysql", "mariadb"], ["sql"]),
    "mssql": ("SQL Server", ["sql server", "ms sql", "mssql", "t-sql", "tsql", "microsoft sql server"], ["sql"]),
    "oracledb": ("Oracle DB", ["oracle db", "oracle database", "pl/sql", "plsql"], ["sql"]),
    "sqlite": ("SQLite", ["sqlite", "sqlite3"], ["sql"]),
    "nosql": ("NoSQL", ["nosql"], []),
    "mongodb": ("MongoDB", ["mongodb", "mongo db", "mongo"], ["nosql"]),
    "redis": ("Redis", ["redis"], ["nosql"]),
    "elasticsearch": ("Elasticsearch", ["elasticsearch", "elastic search", "opensearch"], ["nosql"]),
    "clickhouse": ("ClickHouse", ["clickhouse"], ["sql"]),
    "database": ("Verilənlər bazası", ["database", "databases", "db design", "verilenler bazasi", "melumat bazasi"], []),
    # --- veb
    "html": ("HTML", ["html", "html5"], []),
    "css": ("CSS", ["css", "css3", "scss", "sass", "tailwind", "tailwind css", "bootstrap"], []),
    "react": ("React", ["react", "reactjs", "react.js", "react native"], ["javascript"]),
    "angular": ("Angular", ["angular", "angularjs"], ["typescript"]),
    "vue": ("Vue", ["vue", "vuejs", "vue.js"], ["javascript"]),
    "nextjs": ("Next.js", ["next.js", "nextjs"], ["react"]),
    "nodejs": ("Node.js", ["node.js", "nodejs", "node js", "express.js", "expressjs"], ["javascript"]),
    "django": ("Django", ["django", "django rest framework", "drf"], ["python"]),
    "flask": ("Flask", ["flask"], ["python"]),
    "fastapi": ("FastAPI", ["fastapi", "fast api"], ["python"]),
    "spring": ("Spring", ["spring boot", "springboot", "spring framework", "spring mvc"], ["java"]),
    "dotnet": (".NET", [".net", "dotnet", ".net core", "dotnet core"], ["csharp"]),
    "aspnet": ("ASP.NET", ["asp.net", "aspnet", "asp.net core"], ["dotnet"]),
    "laravel": ("Laravel", ["laravel"], ["php"]),
    "rest": ("REST API", ["rest api", "rest apis", "restful", "restful api", "restful apis"], []),
    "graphql": ("GraphQL", ["graphql"], []),
    # --- data / ML / AI
    "pandas": ("Pandas", ["pandas"], ["python"]),
    "numpy": ("NumPy", ["numpy"], ["python"]),
    "sklearn": ("scikit-learn", ["scikit-learn", "scikit learn", "sklearn"], ["python", "ml"]),
    "tensorflow": ("TensorFlow", ["tensorflow", "tf2"], ["ml", "dl"]),
    "keras": ("Keras", ["keras"], ["ml", "dl"]),
    "pytorch": ("PyTorch", ["pytorch", "torch"], ["ml", "dl"]),
    "ml": ("Machine Learning", ["machine learning", "ml", "masin ogrenmesi", "masin oyrenmesi", "mashin learning"], ["ai"]),
    "dl": ("Deep Learning", ["deep learning", "derin ogrenme", "derin oyrenme", "neural network", "neural networks",
                             "neyron sebeke", "neyron sebekeler"], ["ml"]),
    "nlp": ("NLP", ["nlp", "natural language processing", "tebii dil emali"], ["ai"]),
    "cv_vision": ("Computer Vision", ["computer vision", "komputer gorme", "image processing", "opencv"], ["ai"]),
    "llm": ("LLM", ["llm", "llms", "large language model", "large language models", "boyuk dil modelleri"], ["ai"]),
    "genai": ("Generative AI", ["generative ai", "genai", "gen ai", "gpt", "chatgpt", "openai api"], ["ai"]),
    "rag": ("RAG", ["rag", "retrieval augmented generation", "retrieval-augmented generation"], ["llm"]),
    "langchain": ("LangChain", ["langchain", "llamaindex", "llama index"], ["llm"]),
    "huggingface": ("Hugging Face", ["hugging face", "huggingface", "transformers"], ["ml"]),
    "mlops": ("MLOps", ["mlops", "mlflow", "kubeflow"], ["ml"]),
    "ai": ("AI", ["ai", "artificial intelligence", "suni intellekt"], []),
    "data_analysis": ("Data Analysis", ["data analysis", "data analytics", "data analyst", "melumat analitikasi",
                                        "verilenlerin tehlili", "melumatlarin tehlili", "analitika"], []),
    "statistics": ("Statistika", ["statistics", "statistika", "statistical analysis"], []),
    "spark": ("Spark", ["spark", "pyspark", "apache spark"], []),
    "hadoop": ("Hadoop", ["hadoop", "hdfs"], []),
    "airflow": ("Airflow", ["airflow", "apache airflow"], []),
    "etl": ("ETL", ["etl", "elt", "data pipeline", "data pipelines"], []),
    "powerbi": ("Power BI", ["power bi", "powerbi"], []),
    "tableau": ("Tableau", ["tableau"], []),
    "excel": ("Excel", ["excel", "ms excel", "microsoft excel", "eksel"], []),
    # --- DevOps / bulud
    "docker": ("Docker", ["docker", "docker compose", "docker-compose", "containerization"], []),
    "kubernetes": ("Kubernetes", ["kubernetes", "k8s", "kubectl"], ["docker"]),
    "git": ("Git", ["git", "github", "gitlab", "bitbucket", "version control"], []),
    "cicd": ("CI/CD", ["ci/cd", "ci-cd", "cicd", "ci cd", "jenkins", "github actions", "gitlab ci"], []),
    "linux": ("Linux", ["linux", "ubuntu", "debian", "centos", "rhel"], []),
    "terraform": ("Terraform", ["terraform", "infrastructure as code", "iac"], []),
    "ansible": ("Ansible", ["ansible"], []),
    "nginx": ("Nginx", ["nginx"], []),
    "aws": ("AWS", ["aws", "amazon web services", "ec2", "s3 bucket"], ["cloud"]),
    "azure": ("Azure", ["azure", "microsoft azure"], ["cloud"]),
    "gcp": ("Google Cloud", ["gcp", "google cloud", "google cloud platform"], ["cloud"]),
    "oci": ("Oracle Cloud", ["oci", "oracle cloud"], ["cloud"]),
    "cloud": ("Cloud", ["cloud", "cloud computing", "bulud"], []),
    # --- digər
    "agile": ("Agile", ["agile", "scrum", "kanban"], []),
    "jira": ("Jira", ["jira", "confluence"], []),
    "figma": ("Figma", ["figma"], []),
    "photoshop": ("Photoshop", ["photoshop", "adobe photoshop"], []),
    "sap": ("SAP", ["sap", "sap erp"], []),
    "1c": ("1C", ["1c", "1c:enterprise"], []),
    "powerpoint": ("PowerPoint", ["powerpoint", "power point", "ms powerpoint"], []),
    "project_mgmt": ("Layihə idarəetməsi", ["project management", "layihe idareetmesi", "layihelerin idare olunmasi", "pmp"], []),
    "leadership": ("Liderlik", ["leadership", "liderlik", "team lead", "team leader"], []),
    "teamwork": ("Komanda işi", ["teamwork", "team work", "komanda isi", "komanda ile isleme"], []),
    "communication": ("Kommunikasiya", ["communication skills", "communication", "kommunikasiya", "unsiyyet"], []),
}


# ---------------------------------------------------------------- normallaşdırma
def norm(s) -> str:
    """Kiçik hərf, diakritiksiz (ə→e, ı→i, ö→o...), boşluqlar sıxılmış. Həm lüğət, həm mətn eyni qaydadan keçir."""
    t = str(s or "")
    t = t.replace("İ", "i").replace("I", "i").replace("ı", "i").replace("Ə", "e").replace("ə", "e")
    t = unicodedata.normalize("NFKD", t)
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Mn")
    t = re.sub(r"[‐-―−]", "-", t.lower())
    t = re.sub(r"[ \s]+", " ", t)
    return t.strip()


def _build():
    alias_to_id: dict[str, str] = {}
    for sid, (_, aliases, _p) in _SKILLS.items():
        for a in aliases:
            na = norm(a)
            if na and na not in alias_to_id:
                alias_to_id[na] = sid
    # uzun sinonimlər əvvəl (məs. "spring boot" "spring"-dən əvvəl)
    alts = sorted(alias_to_id, key=len, reverse=True)
    pat = r"(?<![a-z0-9#+.])(" + "|".join(re.escape(a) for a in alts) + r")(?![a-z0-9#+])"
    return alias_to_id, re.compile(pat)


_ALIAS_TO_ID, _RE = _build()


def display(sid: str) -> str:
    return _SKILLS[sid][0] if sid in _SKILLS else sid


def _closure(sid: str, _seen=None) -> set[str]:
    """sid-in özü və bütün parent-ləri (zəncir boyu)."""
    seen = _seen if _seen is not None else set()
    if sid in seen or sid not in _SKILLS:
        return seen
    seen.add(sid)
    for p in _SKILLS[sid][2]:
        _closure(p, seen)
    return seen


def find_skills(text: str) -> list[str]:
    """Mətndə keçən bacarıqların id-ləri (ilk görünmə sırası ilə, təkrarsız)."""
    out: list[str] = []
    for m in _RE.finditer(norm(text)):
        sid = _ALIAS_TO_ID[m.group(1)]
        if sid not in out:
            out.append(sid)
    return out


# ---------------------------------------------------------------- namizəd tərəfi
_SOURCES = (
    ("skills", "bacarıqlar"),
    ("work_experience", "təcrübə"),
    ("projects", "layihələr"),
    ("certifications", "sertifikatlar"),
)


def candidate_index(extracted: dict) -> dict[str, list[str]]:
    """{bacarıq_id: [harada tapıldı]}. Yalnız blind (ad/email/telefonsuz) strukturlaşdırılmış data oxunur."""
    idx: dict[str, list[str]] = {}
    for key, label in _SOURCES:
        val = (extracted or {}).get(key) or []
        items = val if isinstance(val, list) else [val]
        for it in items:
            for sid in find_skills(str(it)):
                lst = idx.setdefault(sid, [])
                if label not in lst:
                    lst.append(label)
    return idx


# ---------------------------------------------------------------- meyar tərəfi
def required_skills(name: str, description: str = "") -> tuple[list[str], str]:
    """(tələb olunan bacarıq id-ləri, əsas: "name" | "description" | "")."""
    in_name = find_skills(name)
    if in_name:
        return in_name, "name"
    in_desc = find_skills(description)
    if in_desc:
        return in_desc, "description"
    return [], ""


def match_criterion(name: str, description: str, index: dict[str, list[str]]) -> dict | None:
    """Meyarın deterministik yoxlaması. Meyarda lüğətdən heç bir bacarıq yoxdursa None (yalnız model qiymətləndirir)."""
    req, basis = required_skills(name, description)
    if not req:
        return None
    matched, missing, details = [], [], []
    for r in req:
        via = None
        if r in index:
            via, srcs = r, index[r]
        else:
            for c in index:  # parent zənciri: React → JavaScript, PostgreSQL → SQL
                if r in _closure(c):
                    via, srcs = c, index[c]
                    break
        if via is None:
            missing.append(r)
            continue
        matched.append(r)
        label = display(r) + ("" if via == r else f" ({display(via)} ilə)")
        details.append(f"{label} [{', '.join(srcs)}]")
    if basis == "name":
        coverage = len(matched) / len(req)
    else:  # təsvirdəkilər nümunədir: yarısı kifayətdir
        coverage = min(1.0, len(matched) / max(1, math.ceil(len(req) / 2)))
    parts = []
    if details:
        parts.append("tapıldı: " + "; ".join(details))
    if missing:
        parts.append("tapılmadı: " + ", ".join(display(x) for x in missing))
    text = f"Sinonim yoxlaması ({int(round(coverage * 100))}%): " + (" | ".join(parts) or "heç nə tapılmadı") + "."
    return {
        "required": [display(x) for x in req],
        "matched": [display(x) for x in matched],
        "missing": [display(x) for x in missing],
        "coverage": round(coverage, 3),
        "basis": basis,
        "text": text,
    }
