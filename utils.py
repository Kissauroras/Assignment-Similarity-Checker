import os
import html

from docx import Document
from PyPDF2 import PdfReader
import zipfile
import tempfile
try:
    from PIL import Image
except Exception:
    Image = None
try:
    import pytesseract
except Exception:
    pytesseract = None
try:
    import mammoth
except Exception:
    mammoth = None


# 常见可直接按文本读取的扩展名（含代码文件）
PLAIN_TEXT_EXTENSIONS = {
    '.txt', '.py', '.java', '.c', '.cpp', '.cc', '.h', '.hpp', '.js', '.ts',
    '.jsx', '.tsx', '.html', '.css', '.sql', '.sh', '.php', '.go', '.rs',
    '.rb', '.kt', '.swift', '.cs', '.md', '.json', '.yaml', '.yml', '.xml',
    '.csv', '.ini', '.toml', '.log'
}


def extract_text_from_file(file_path, filename):
    extension = detect_file_extension(file_path, filename)

    try:
        if extension in PLAIN_TEXT_EXTENSIONS:
            return _read_plain_text_file(file_path)
        if extension == '.docx':
            document = Document(file_path)
            parts = []
            # 普通段落
            for p in document.paragraphs:
                if p.text and p.text.strip():
                    parts.append(p.text.strip())
            # 表格内文本也常包含有价值内容
            for table in document.tables:
                for row in table.rows:
                    for cell in row.cells:
                        if cell.text and cell.text.strip():
                            parts.append(cell.text.strip())
            raw = '\n'.join(parts)
            cleaned = _clean_extracted_text(raw)
            # 如果抽取文本过短，尝试 OCR 提取图片中的文字
            if len(cleaned) < 200 and pytesseract and Image:
                try:
                    ocr_text = _ocr_images_from_docx(file_path)
                    if ocr_text and ocr_text.strip():
                        combined = cleaned + '\n' + ocr_text
                        return _clean_extracted_text(combined)
                except Exception:
                    # OCR 失败则忽略
                    pass

            return cleaned
        if extension == '.pdf':
            reader = PdfReader(file_path)
            extracted_pages = []
            for page in reader.pages:
                page_text = page.extract_text() or ''
                if page_text:
                    extracted_pages.append(page_text)
            return '\n'.join(extracted_pages)
    except Exception:
        return ''

    return ''


def _read_plain_text_file(file_path: str) -> str:
    """以容错方式读取普通文本/代码文件。"""
    # 优先 utf-8，失败后降级 gbk/latin-1，避免代码文件被误判为空
    for encoding in ('utf-8', 'gbk', 'latin-1'):
        try:
            with open(file_path, 'r', encoding=encoding, errors='strict') as file_handle:
                return file_handle.read()
        except Exception:
            continue

    # 最后兜底：忽略非法字节，尽量提取可比对文本
    try:
        with open(file_path, 'r', encoding='utf-8', errors='ignore') as file_handle:
            return file_handle.read()
    except Exception:
        return ''


def detect_file_extension(file_path: str, filename: str = '') -> str:
    """尽可能准确地判断文件类型。

    如果文件名没有标准扩展名，但内容是 docx（zip 内含 word/document.xml），
    也返回 '.docx'，以便预览和解析逻辑正常工作。
    """
    extension = os.path.splitext(filename or file_path)[1].lower()
    if extension:
        return extension

    try:
        with zipfile.ZipFile(file_path, 'r') as z:
            names = z.namelist()
            if 'word/document.xml' in names or any(name.startswith('word/') for name in names):
                return '.docx'
    except Exception:
        pass

    return ''


def _clean_extracted_text(text: str) -> str:
    """做基本清理：去掉常见封面/模板词、连续空白，并返回纯文本。

    这能在文档含大量封面/年级/学院等统一模板时减少误判。
    """
    if not text:
        return ''
    s = text
    # 常见中文封面/模板短语（可根据需要扩展）
    templates = [
        '计算机与软件工程学院', '上机实验报告', '实验报告', '学年', '学期',
        '第 1 学期', '第 2 学期', '（ 25/26 学年 第 2学期 ）', '学生姓名', '学号',
    ]
    for phrase in templates:
        s = s.replace(phrase, '')

    # 去掉多余空白
    s = '\n'.join(line.strip() for line in s.splitlines() if line.strip())
    # 如果长度很短，直接返回原始小段（但已去掉模板）
    return s


def _ocr_images_from_docx(docx_path: str, lang: str = 'chi_sim+eng') -> str:
    """从 docx(zip) 中提取图片并对图片运行 OCR，返回拼接的 OCR 文本。

    依赖 pytesseract 和 Pillow；若不可用，抛出 ImportError。
    """
    if not pytesseract or not Image:
        raise ImportError('pytesseract or Pillow not available')
    texts = []
    with zipfile.ZipFile(docx_path, 'r') as z:
        for name in z.namelist():
            if name.startswith('word/media/'):
                try:
                    data = z.read(name)
                except Exception:
                    continue
                # 写入临时文件
                suffix = os.path.splitext(name)[1]
                with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                    tmp.write(data)
                    tmp_path = tmp.name
                try:
                    img = Image.open(tmp_path)
                    # 预处理：转为 RGB
                    if img.mode != 'RGB':
                        img = img.convert('RGB')
                    txt = pytesseract.image_to_string(img, lang=lang)
                    if txt and txt.strip():
                        texts.append(txt.strip())
                except Exception:
                    pass
                finally:
                    try:
                        os.remove(tmp_path)
                    except Exception:
                        pass
    return '\n'.join(texts)


def convert_docx_to_html(file_path: str) -> str:
    """把 docx 转成可在网页中展示的 HTML。

    优先使用 mammoth 保留标题、表格和图片；如果依赖缺失或转换失败，
    返回一个简单的错误提示段落。mammoth 的内部转换警告会被静默忽略，
    避免在页面中出现冗长提示。
    """
    if not mammoth:
        return '<p class="text-danger">docx 在线预览依赖 mammoth，当前环境未安装。</p>'

    try:
        with open(file_path, 'rb') as docx_file:
            result = mammoth.convert_to_html(
                docx_file,
                convert_image=mammoth.images.data_uri,
            )

        html_value = result.value or ''
        # 仅返回 HTML，不展示 mammoth 的 warning messages
        return html_value or '<p class="text-muted">未能从 docx 中提取到可预览内容。</p>'
    except Exception as exc:
        return f'<p class="text-danger">docx 转 HTML 失败：{html.escape(str(exc))}</p>'
