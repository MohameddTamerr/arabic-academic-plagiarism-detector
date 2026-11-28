# -*- coding: utf-8 -*-
"""
إعدادات المنظومة الأكاديمية (Academic Integrity Configuration)
تدعم القراءة من متغيرات البيئة مع قيم افتراضية آمنة للتشغيل المحلي أوفلاين بالكامل.
مُهيئة للتحول المستقبلي إلى خادم مركزي وشبكة داخلية (LAN) دون تعديل الكود.
"""

import os
import secrets
import sys
import tempfile
from pathlib import Path

# المسارات الأساسية للنظام
BASE_DIR = Path(__file__).resolve().parent

# مسار الحزمة المجمعة (Frozen Bundle Directory)
IS_FROZEN = getattr(sys, 'frozen', False)
BUNDLE_DIR = Path(getattr(sys, '_MEIPASS', BASE_DIR)).resolve()

# مسارات النمط المحمول ونمط الملف التنفيذي الموحد (Single EXE & Portable Layout)
SINGLE_EXE_MODE = IS_FROZEN or os.environ.get('SINGLE_EXE_MODE', '0') == '1'
PORTABLE_MODE = SINGLE_EXE_MODE or os.environ.get('PORTABLE_MODE', '0') == '1'
PRODUCTION_MODE = SINGLE_EXE_MODE or PORTABLE_MODE or os.environ.get('PRODUCTION_MODE', '0') == '1'
PORTABLE_ROOT = Path(os.environ.get('PORTABLE_ROOT', BASE_DIR)).resolve()


# مجلد بيانات التطبيق المحلي (أوفلاين)
_RAW_APPDATA = os.environ.get('APPDATA', os.path.expanduser('~'))
_RAW_LOCALAPPDATA = os.environ.get('LOCALAPPDATA', _RAW_APPDATA)
LIVE_DEFAULT_SQLITE_PATH = (Path(_RAW_APPDATA) / 'ArabicPlagiarismDetector' / 'papers.db').resolve()
LIVE_SINGLE_EXE_SQLITE_PATH = (Path(_RAW_LOCALAPPDATA) / 'ArabicAcademicPlagiarismSystem' / 'Data' / 'Database' / 'papers.db').resolve()

CURRENT_DEPLOYMENT_MODE = SINGLE_EXE_MODE or (
    not PORTABLE_MODE and os.environ.get('TESTING') != '1'
    and 'APPDATA_OVERRIDE' not in os.environ
)

if CURRENT_DEPLOYMENT_MODE:
    DATA_ROOT = Path(os.environ.get('ARABIC_APP_DATA_DIR', Path(_RAW_LOCALAPPDATA) / 'ArabicAcademicPlagiarismSystem' / 'Data')).resolve()
    APPDATA_DIR = DATA_ROOT
    DATABASE_DIR = Path(os.environ.get('DATABASE_DIR', DATA_ROOT / 'Database'))
    CONFIG_DIR = Path(os.environ.get('CONFIG_DIR', DATA_ROOT / 'Config'))
    LOGS_DIR = Path(os.environ.get('LOGS_DIR', DATA_ROOT / 'Logs'))
    STORAGE_ROOT = Path(os.environ.get('STORAGE_ROOT', DATA_ROOT / 'Storage'))
    BACKUP_DIR = Path(os.environ.get('BACKUP_DIR', DATA_ROOT / 'Backups'))
    DIAGNOSTICS_DIR = Path(os.environ.get('DIAGNOSTICS_DIR', DATA_ROOT / 'Diagnostics'))
elif PORTABLE_MODE:
    APPDATA_DIR = PORTABLE_ROOT
    DATABASE_DIR = Path(os.environ.get('DATABASE_DIR', PORTABLE_ROOT / 'Database'))
    CONFIG_DIR = Path(os.environ.get('CONFIG_DIR', PORTABLE_ROOT / 'Config'))
    LOGS_DIR = Path(os.environ.get('LOGS_DIR', PORTABLE_ROOT / 'Logs'))
    STORAGE_ROOT = Path(os.environ.get('STORAGE_ROOT', PORTABLE_ROOT / 'Storage'))
    BACKUP_DIR = Path(os.environ.get('BACKUP_DIR', PORTABLE_ROOT / 'Backups'))
    DIAGNOSTICS_DIR = Path(os.environ.get('DIAGNOSTICS_DIR', PORTABLE_ROOT / 'Diagnostics'))
elif os.environ.get('TESTING') == '1' and 'APPDATA_OVERRIDE' not in os.environ:
    APPDATA_DIR = Path(tempfile.gettempdir()) / 'ArabicPlagiarismDetector_test'
    DATABASE_DIR = APPDATA_DIR
    CONFIG_DIR = APPDATA_DIR
    LOGS_DIR = Path(os.environ.get('LOGS_DIR', APPDATA_DIR / 'logs'))
    STORAGE_ROOT = Path(os.environ.get('STORAGE_ROOT', APPDATA_DIR / 'storage'))
    BACKUP_DIR = Path(os.environ.get('BACKUP_DIR', STORAGE_ROOT / 'backups'))
    DIAGNOSTICS_DIR = Path(os.environ.get('DIAGNOSTICS_DIR', APPDATA_DIR / 'diagnostics'))
else:
    APPDATA_DIR = Path(os.environ.get('APPDATA_OVERRIDE', _RAW_APPDATA)) / 'ArabicPlagiarismDetector'
    DATABASE_DIR = APPDATA_DIR
    CONFIG_DIR = APPDATA_DIR
    LOGS_DIR = Path(os.environ.get('LOGS_DIR', APPDATA_DIR / 'logs'))
    STORAGE_ROOT = Path(os.environ.get('STORAGE_ROOT', APPDATA_DIR / 'storage'))
    BACKUP_DIR = Path(os.environ.get('BACKUP_DIR', STORAGE_ROOT / 'backups'))
    DIAGNOSTICS_DIR = Path(os.environ.get('DIAGNOSTICS_DIR', APPDATA_DIR / 'diagnostics'))


# التأكد من إنشاء المجلدات المطلوبة محلياً
APPDATA_DIR.mkdir(parents=True, exist_ok=True)
DATABASE_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)
STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
BACKUP_DIR.mkdir(parents=True, exist_ok=True)
DIAGNOSTICS_DIR.mkdir(parents=True, exist_ok=True)

# تطبيق سمة الإخفاء في بيئة ويندوز (استعراض ملفات) دون إخفاء السجلات أو النسخ الاحتياطية
if sys.platform == "win32" and (SINGLE_EXE_MODE or PORTABLE_MODE):
    try:
        from app.utils.windows_security import apply_windows_hidden_attribute
        apply_windows_hidden_attribute(DATABASE_DIR)
        apply_windows_hidden_attribute(CONFIG_DIR)
    except Exception:
        pass

# مسار التخزين وقواعد البيانات (محلي دائماً على القرص الصلب)
DEFAULT_SQLITE_PATH = (DATABASE_DIR / 'papers.db').resolve()

# تهيئة ونوع محرك قاعدة البيانات (Database Backend Selection)
DB_BACKEND = os.environ.get('DB_BACKEND', os.environ.get('DATABASE_BACKEND', 'sqlite')).strip().lower()
if DB_BACKEND not in ('sqlite', 'postgresql'):
    DB_BACKEND = 'sqlite'

# معلمات خادم PostgreSQL للشبكات الداخلية المعزولة
DB_HOST = os.environ.get('DB_HOST', '127.0.0.1')
DB_PORT = int(os.environ.get('DB_PORT', 5432))
DB_NAME = os.environ.get('DB_NAME', 'plagiarism_db')
DB_USER = os.environ.get('DB_USER', 'plagiarism_app')
DB_PASSWORD = os.environ.get('DB_PASSWORD', '')

# إعدادات مجمع الاتصالات (Connection Pool Tuning)
DB_POOL_SIZE = int(os.environ.get('DB_POOL_SIZE', 10))
DB_MAX_OVERFLOW = int(os.environ.get('DB_MAX_OVERFLOW', 20))
DB_POOL_TIMEOUT = int(os.environ.get('DB_POOL_TIMEOUT', 30))
DB_POOL_RECYCLE = int(os.environ.get('DB_POOL_RECYCLE', 1800))

# تكوين DATABASE_URL المعتمد
if DB_BACKEND == 'postgresql':
    if os.environ.get('DATABASE_URL'):
        DATABASE_URL = os.environ['DATABASE_URL']
    else:
        auth_part = f"{DB_USER}:{DB_PASSWORD}@" if DB_PASSWORD else f"{DB_USER}@"
        DATABASE_URL = f"postgresql://{auth_part}{DB_HOST}:{DB_PORT}/{DB_NAME}"
else:
    DATABASE_URL = os.environ.get('DATABASE_URL', f"sqlite:///{DEFAULT_SQLITE_PATH.as_posix()}")


def get_masked_database_url(url: str = None) -> str:
    """إخفاء كلمة المرور وبيانات الاعتماد من أي DSN لتفادي تسريبها في السجلات ونقاط الفحص."""
    target = url or DATABASE_URL
    if not target or not target.startswith('postgresql'):
        return target
    import re
    return re.sub(r':([^:@]+)@', r':***@', target)


# مجلد التخزين المؤقت والملفات المرفوعة
TEMP_UPLOAD_DIR = Path(os.environ.get('TEMP_UPLOAD_DIR', STORAGE_ROOT / 'temp_uploads'))
TEMP_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

# مجلد النماذج المحلية أوفلاين
MODELS_DIR = BUNDLE_DIR / 'models'
SEMANTIC_MODEL_IDENTIFIER = os.environ.get(
    'SEMANTIC_MODEL_IDENTIFIER',
    'intfloat/multilingual-e5-small',
)
SEMANTIC_MODEL_NAME = os.environ.get(
    'SEMANTIC_MODEL_NAME',
    'local/multilingual-e5-small-qint8',
)
SEMANTIC_MODEL_PATH = Path(os.environ.get(
    'SEMANTIC_MODEL_PATH',
    MODELS_DIR / 'models--intfloat--multilingual-e5-small',
))
SEMANTIC_MODEL_FILE = os.environ.get(
    'SEMANTIC_MODEL_FILE',
    'onnx/model_qint8_generic.onnx',
)
SEMANTIC_MODEL_VERSION = os.environ.get(
    'SEMANTIC_MODEL_VERSION',
    '614241f622f53c4eeff9890bdc4f31cfecc418b3-int8-generic-v1',
)
SEMANTIC_MODEL_REVISION = os.environ.get(
    'SEMANTIC_MODEL_REVISION',
    '614241f622f53c4eeff9890bdc4f31cfecc418b3',
)
# E5 similarity scores have a high multilingual baseline.  Keep the public
# threshold configurable, but never accept weaker semantic evidence than this
# model-specific floor.
SEMANTIC_MODEL_MIN_SCORE = float(os.environ.get('SEMANTIC_MODEL_MIN_SCORE', '0.84'))
SEMANTIC_QUERY_PREFIX = 'query: '
SEMANTIC_PASSAGE_PREFIX = 'passage: '
SEMANTIC_CACHE_DIR = Path(os.environ.get('SEMANTIC_CACHE_DIR', STORAGE_ROOT / 'semantic_cache'))
SEMANTIC_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Stage 3 disk-backed lexical index. It is local-only and contains normalized
# source tokens, never uploaded documents or model artefacts.
RETRIEVAL_INDEX_DIR = Path(os.environ.get('RETRIEVAL_INDEX_DIR', STORAGE_ROOT / 'retrieval_index'))

# مفتاح الجلسة الآمن (Flask Secret Key)
_SECRET_KEY_FILE = CONFIG_DIR / '.secret_key'
if os.environ.get('SECRET_KEY'):
    SECRET_KEY = os.environ['SECRET_KEY']
else:
    if not _SECRET_KEY_FILE.exists():
        with open(_SECRET_KEY_FILE, 'w', encoding='utf-8') as f:
            f.write(secrets.token_hex(32))
    try:
        with open(_SECRET_KEY_FILE, 'r', encoding='utf-8') as f:
            SECRET_KEY = f.read().strip()
    except Exception:
        SECRET_KEY = secrets.token_hex(32)

# مسار ملف إعدادات المستخدم إن وُجد
SETTINGS_FILE = CONFIG_DIR / 'academic_settings.json'


# إعدادات تشغيل الخادم
HOST = os.environ.get('HOST', '127.0.0.1')
PORT = int(os.environ.get('PORT', 5000))
DEBUG = False if PRODUCTION_MODE else (os.environ.get('FLASK_DEBUG', '0') == '1')


# الحدود الأكاديمية الافتراضية القابلة للتخصيص
DEFAULT_SETTINGS = {
    'shingle_size': 4,                     # حجم متوالية الكلمات لكشف النسخ الحرفي (4 أنسب للعربي)
    'jaccard_threshold': 0.33,             # عتبة النسخ الحرفي (Jaccard >= 33%) — خُفِّضت لتناسب التصريف العربي
    'tfidf_threshold': 0.35,               # عتبة إعادة الصياغة اللفظية (Cosine >= 35%)
    'semantic_threshold': 0.87,            # عتبة دلالية محافظة؛ تلتقط إعادة الصياغة القوية وتحد من تشابه الموضوع فقط
    'min_sentence_words': 4,               # الحد الأدنى لكلمات الجملة المعتبرة
    'allowed_similarity_pct': 20.0,        # النسبة الكلية المسموح بها للاستلال
    'words_per_page': 250,                 # معدل الكلمات التقديري لكل صفحة
    'max_allowed_pages_per_source': 5.0,   # الحد الأقصى للصفحات المقتبسة من مرجع واحد
    'enable_semantic_model': True,         # النموذج متعدد اللغات مضمّن محلياً؛ يفشل بأمان إلى الكشف المعجمي إن تعذر تشغيله
    'enable_ocr': True,                    # تفعيل OCR المشروط عند توفر Tesseract
    'detection_profile': 'BALANCED',       # أنماط الكشف: LIGHT, BALANCED, ADVANCED
    'max_candidate_retrieval': 50,         # أقصى عدد مرشحين للفقرة الواحدة لتفادي البطء
    'candidate_retrieval_mode': 'dual_channel',  # نمط الاسترجاع: 'dual_channel' (RC2) أو 'baseline' (RC1)
    'enable_persistent_retrieval': True,
    'persistent_retrieval_mode': 'bm25',
    'bm25_k1': 1.2,
    'bm25_b': 0.75,
    # Stage 4 remains experimental until independently labelled Arabic data
    # supports an operational semantic calibration. It never changes coverage.
    'enable_hybrid_semantic_retrieval': False,
    'hybrid_semantic_top_k': 50,
    'hybrid_rrf_k': 60,
    'semantic_evidence_limit': 5,
    'common_text_filter_mode': 'span_level',    # فلترة النصوص الشائعة: 'span_level' (RC2) أو 'baseline' (RC1)
    'citation_filter_mode': 'refined',          # كاشف الاستشهاد: 'refined' (RC2) أو 'baseline' (RC1)
    # Stage 5 enriches reports only; it does not auto-exclude lexical evidence.
    'enable_citation_intelligence': True,
    # Stage 6 is deliberately opt-in.  Evidence-review decisions require a
    # separately approved storage migration; the application must therefore
    # continue to operate exactly as before until an administrator enables it.
    'enable_reviewer_evidence_workflow': False,
    # Stage 8 AI-writing analysis is intentionally unavailable until a
    # provenance-labelled Arabic academic dataset supports calibration.
    'enable_experimental_ai_writing_analysis': True,
    'enable_ai_research_mode': True,
    'ai_research_model': 'hybrid_ensemble',
    # CAMeL Tools integration option (Phase 2). Preserves standard fallback by default.
    'enable_camel_preprocessing': False,
    'camel_normalization_mode': 'standard',
}

# Keep an existing current-root settings file authoritative for compatibility.
# Never import settings from another deployment's data root.
_EXISTING_ROOT_SETTINGS = APPDATA_DIR / 'academic_settings.json'
if _EXISTING_ROOT_SETTINGS.exists():
    SETTINGS_FILE = _EXISTING_ROOT_SETTINGS

# ─── إعدادات الأمان وتدقيق المدخلات (Phase 13: Upload & Ingestion Security Limits) ───
ALLOWED_EXTENSIONS = {'.pdf', '.docx', '.txt'}
BCRYPT_ROUNDS = 12

# الحدود القصوى للأحجام والملفات
MAX_UPLOAD_BYTES = int(os.environ.get('MAX_UPLOAD_BYTES', 500 * 1024 * 1024))          # 500 MB للملف الفردي
MAX_BATCH_TOTAL_BYTES = int(os.environ.get('MAX_BATCH_TOTAL_BYTES', 1024 * 1024 * 1024)) # 1024 MB لإجمالي الدفعة
MAX_THESIS_TOTAL_BYTES = int(os.environ.get('MAX_THESIS_TOTAL_BYTES', 500 * 1024 * 1024)) # 500 MB لإجمالي الرسالة
MAX_REFERENCE_UPLOAD_BYTES = int(os.environ.get('MAX_REFERENCE_UPLOAD_BYTES', 500 * 1024 * 1024)) # 500 MB لملف المرجع

MAX_FILES_PER_BATCH = int(os.environ.get('MAX_FILES_PER_BATCH', 100))
MAX_FILES_PER_THESIS = int(os.environ.get('MAX_FILES_PER_THESIS', 50))

MAX_PDF_PAGES = int(os.environ.get('MAX_PDF_PAGES', 10000))
MAX_DOCX_ENTRIES = int(os.environ.get('MAX_DOCX_ENTRIES', 5000))
MAX_DOCX_UNCOMPRESSED_BYTES = int(os.environ.get('MAX_DOCX_UNCOMPRESSED_BYTES', 500 * 1024 * 1024)) # 500 MB
MAX_DOCX_COMPRESSION_RATIO = float(os.environ.get('MAX_DOCX_COMPRESSION_RATIO', 100.0))
MAX_DOCX_SINGLE_ENTRY_BYTES = int(os.environ.get('MAX_DOCX_SINGLE_ENTRY_BYTES', 100 * 1024 * 1024)) # 100 MB
MAX_TXT_BYTES = int(os.environ.get('MAX_TXT_BYTES', 100 * 1024 * 1024)) # 100 MB

MAX_CONTENT_LENGTH = MAX_BATCH_TOTAL_BYTES  # سقف طلب Flask الإجمالي (1024 MB)

# الحد الأقصى لعمليات الفحص والمهام المتزامنة لحماية موارد الخادم (Phase 17 Concurrency Bounds)
MAX_CONCURRENT_SCANS = int(os.environ.get('MAX_CONCURRENT_SCANS', 2))


def _detect_safe_ocr_concurrency(cpu_count: int = None, memory_gb: float = None) -> int:
    """Choose a conservative OCR slot count from CPU and physical memory."""
    cpu_count = max(1, cpu_count if cpu_count is not None else (os.cpu_count() or 1))
    if memory_gb is None:
        try:
            import psutil
            memory_gb = psutil.virtual_memory().total / (1024 ** 3)
        except Exception:
            memory_gb = 4.0

    if cpu_count <= 2 or memory_gb < 4:
        return 1
    if cpu_count <= 4 or memory_gb < 8:
        return 2
    if cpu_count <= 8 or memory_gb < 16:
        return 3
    return 4


_DEFAULT_OCR_CONCURRENCY = _detect_safe_ocr_concurrency()
MAX_CONCURRENT_OCR_JOBS = max(1, int(os.environ.get('MAX_CONCURRENT_OCR_JOBS', _DEFAULT_OCR_CONCURRENCY)))
PDF_OCR_WORKERS = max(1, int(os.environ.get('PDF_OCR_WORKERS', MAX_CONCURRENT_OCR_JOBS)))
PDF_OCR_DPI = max(150, min(300, int(os.environ.get('PDF_OCR_DPI', 220))))
SMART_PDF_OCR_ENABLED = os.environ.get('SMART_PDF_OCR_ENABLED', '1') == '1'
PDF_NATIVE_TEXT_MIN_WORDS = max(20, int(os.environ.get('PDF_NATIVE_TEXT_MIN_WORDS', 30)))
PDF_NATIVE_TEXT_MIN_QUALITY = max(
    0.50,
    min(1.0, float(os.environ.get('PDF_NATIVE_TEXT_MIN_QUALITY', 0.82))),
)
OCR_CACHE_ENABLED = os.environ.get('OCR_CACHE_ENABLED', '1') == '1'
OCR_CACHE_DIR = Path(os.environ.get('OCR_CACHE_DIR', STORAGE_ROOT / 'ocr_cache'))
OCR_CACHE_DIR.mkdir(parents=True, exist_ok=True)
PDF_EXTRACTION_CACHE_ENABLED = os.environ.get('PDF_EXTRACTION_CACHE_ENABLED', '1') == '1'
PDF_EXTRACTION_CACHE_DIR = Path(
    os.environ.get('PDF_EXTRACTION_CACHE_DIR', STORAGE_ROOT / 'pdf_extraction_cache')
)
PDF_EXTRACTION_CACHE_DIR.mkdir(parents=True, exist_ok=True)
PDF_EXTRACTION_CACHE_MAX_MB = max(
    128,
    int(os.environ.get('PDF_EXTRACTION_CACHE_MAX_MB', 1024)),
)
PDF_PREVIEW_CACHE_DIR = Path(os.environ.get('PDF_PREVIEW_CACHE_DIR', STORAGE_ROOT / 'pdf_preview_cache'))
PDF_PREVIEW_CACHE_DIR.mkdir(parents=True, exist_ok=True)
PDF_PREVIEW_CACHE_MAX_MB = max(64, int(os.environ.get('PDF_PREVIEW_CACHE_MAX_MB', 512)))
PDF_PREVIEW_BROWSER_MAX_AGE = max(60, int(os.environ.get('PDF_PREVIEW_BROWSER_MAX_AGE', 3600)))
MAX_CONCURRENT_INDEX_BUILDS = int(os.environ.get('MAX_CONCURRENT_INDEX_BUILDS', 1))
MAX_CONCURRENT_BACKUPS = int(os.environ.get('MAX_CONCURRENT_BACKUPS', 1))
OCR_LOCK_TIMEOUT_SECONDS = int(os.environ.get('OCR_LOCK_TIMEOUT_SECONDS', 60))
OCR_PAGE_TIMEOUT_SECONDS = max(1, int(os.environ.get('OCR_PAGE_TIMEOUT_SECONDS', 120)))
OCR_LOCK_FILE = os.environ.get('OCR_LOCK_FILE', '')

# سقف طابور المهام وضغط العمل الخلفي (Backpressure & Queue Limits)
MAX_QUEUED_JOBS = int(os.environ.get('MAX_QUEUED_JOBS', 1000))
MAX_QUEUED_SCAN_ITEMS = int(os.environ.get('MAX_QUEUED_SCAN_ITEMS', 500))
JOB_HEARTBEAT_INTERVAL_SECONDS = int(os.environ.get('JOB_HEARTBEAT_INTERVAL_SECONDS', 10))
JOB_STUCK_HEARTBEAT_MINUTES = int(os.environ.get('JOB_STUCK_HEARTBEAT_MINUTES', 5))
JOB_RETENTION_DAYS = int(os.environ.get('JOB_RETENTION_DAYS', 30))

# البادئة الرسمية للرقم المرجعي للأبحاث الأكاديمية
RESEARCH_REFERENCE_PREFIX = os.environ.get('RESEARCH_REFERENCE_PREFIX', 'RES')

# ─── عتبات المراقبة والجاهزية التشغيلية (Phase 11: Operational Health Thresholds) ───
DISK_WARNING_PERCENT = int(os.environ.get('DISK_WARNING_PERCENT', 15))      # تنبيه عند انخفاض المساحة المتاحة عن 15%
DISK_CRITICAL_PERCENT = int(os.environ.get('DISK_CRITICAL_PERCENT', 5))     # حالة حرجة عند انخفاض المساحة المتاحة عن 5%
STUCK_JOB_MINUTES = int(os.environ.get('STUCK_JOB_MINUTES', 30))           # اعتبار المهمة عالقة بعد 30 دقيقة من المعالجة
BACKUP_MAX_AGE_HOURS = int(os.environ.get('BACKUP_MAX_AGE_HOURS', 48))      # اعتبار النسخ متأخرة إذا تجاوز عمر آخر نسخة 48 ساعة
HEALTH_AUTO_REFRESH_SECONDS = int(os.environ.get('HEALTH_AUTO_REFRESH_SECONDS', 30))  # الفاصل الزمني لتحديث لوحة الصحة
AUDIT_ALERT_SUPPRESSION_SECONDS = int(os.environ.get('AUDIT_ALERT_SUPPRESSION_SECONDS', 300))  # كتم تكرار التنبيهات في سجل التدقيق

# ─── إعدادات المصادقة وأمان الجلسات (Phase 14: Authentication & Session Hardening) ───
AUTH_PASSWORD_MIN_LENGTH = int(os.environ.get('AUTH_PASSWORD_MIN_LENGTH', 8))  # الحد الأدنى لطول كلمة المرور (8 خانات)
AUTH_SESSION_IDLE_TIMEOUT_MINUTES = int(os.environ.get('AUTH_SESSION_IDLE_TIMEOUT_MINUTES', 30))  # مهلة الخمول للجلسة
AUTH_SESSION_MAX_LIFETIME_HOURS = int(os.environ.get('AUTH_SESSION_MAX_LIFETIME_HOURS', 8))  # السقف الزمني المطلق للجلسة
AUTH_MAX_LOGIN_ATTEMPTS = int(os.environ.get('AUTH_MAX_LOGIN_ATTEMPTS', 5))  # محاولات الدخول الخاطئة للحساب قبل القفل المؤقت
AUTH_MAX_IP_ATTEMPTS = int(os.environ.get('AUTH_MAX_IP_ATTEMPTS', 20))  # محاولات الدخول الخاطئة للـ IP قبل الكبح
AUTH_LOCKOUT_DURATION_MINUTES = int(os.environ.get('AUTH_LOCKOUT_DURATION_MINUTES', 15))  # مدة القفل الأولي بالدقائق
AUTH_EXTENDED_LOCKOUT_DURATION_MINUTES = int(os.environ.get('AUTH_EXTENDED_LOCKOUT_DURATION_MINUTES', 60))  # مدة القفل عند التكرار
AUTH_COOKIE_HTTPONLY = True
AUTH_COOKIE_SAMESITE = os.environ.get('AUTH_COOKIE_SAMESITE', 'Lax')
AUTH_COOKIE_SECURE = os.environ.get('AUTH_COOKIE_SECURE', 'false').lower() in ('true', '1', 'yes')
AUTH_CSRF_ENABLED = os.environ.get('AUTH_CSRF_ENABLED', 'true').lower() in ('true', '1', 'yes')
APP_ENV = 'production' if PRODUCTION_MODE else os.environ.get('APP_ENV', 'development')


