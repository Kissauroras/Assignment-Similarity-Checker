import ast
import os
import re

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
import numpy as np


CODE_EXTENSIONS = {
    '.py', '.java', '.c', '.cpp', '.cc', '.h', '.hpp', '.js', '.ts', '.jsx', '.tsx',
    '.html', '.css', '.sql', '.sh', '.php', '.go', '.rs', '.rb', '.kt', '.swift', '.cs'
}


def is_code_file(filename):
    if not filename:
        return False
    extension = os.path.splitext(filename)[1].lower()
    return extension in CODE_EXTENSIONS


def analysis_mode_label(filename):
    return '代码静态检查' if is_code_file(filename) else '文本相似度'


def normalize_code_text(text):
    if not text:
        return ''

    normalized_lines = []
    for raw_line in text.splitlines():
        line = raw_line
        line = re.sub(r'""".*?"""', ' ', line)
        line = re.sub(r"'''.*?'''", ' ', line)
        line = re.sub(r'//.*$', '', line)
        line = re.sub(r'#.*$', '', line)
        line = re.sub(r'/\*.*?\*/', '', line)
        line = re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"', ' STRING ', line)
        line = re.sub(r"'[^'\\]*(?:\\.[^'\\]*)*'", ' STRING ', line)
        line = re.sub(r'\b\d+(?:\.\d+)?\b', ' NUM ', line)
        line = re.sub(r'\s+', ' ', line).strip()
        if line:
            normalized_lines.append(line)

    return '\n'.join(normalized_lines)


def build_code_static_summary(code_text, filename=''):
    text = code_text or ''
    lines = text.splitlines()
    todo_count = len(re.findall(r'\bTODO\b|\bFIXME\b', text, flags=re.IGNORECASE))
    print_count = len(re.findall(r'\bprint\s*\(', text))
    long_line_count = sum(1 for line in lines if len(line) > 120)
    empty_line_count = sum(1 for line in lines if not line.strip())

    points = []
    points.append(f'代码行数：{len(lines)} 行')
    if todo_count:
        points.append(f'发现 {todo_count} 处待办标记，建议先补齐')
    if print_count:
        points.append(f'发现 {print_count} 处 print 调试输出，提交前可考虑清理')
    if long_line_count:
        points.append(f'发现 {long_line_count} 行过长内容，建议拆分')
    if empty_line_count:
        points.append(f'包含 {empty_line_count} 行空行，整体结构尚可')

    if filename and os.path.splitext(filename)[1].lower() == '.py':
        try:
            tree = ast.parse(text)
            func_count = sum(1 for node in ast.walk(tree) if isinstance(node, ast.FunctionDef))
            class_count = sum(1 for node in ast.walk(tree) if isinstance(node, ast.ClassDef))
            import_count = sum(1 for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)))
            points.insert(1, f'Python 结构：{func_count} 个函数、{class_count} 个类、{import_count} 处导入')
        except SyntaxError:
            points.insert(1, 'Python 语法检查未通过，建议先修正语法问题')

    headline = '代码静态检查'
    summary = '系统会结合代码结构、调试痕迹和待办标记给出批改参考。'
    if todo_count or print_count or long_line_count:
        summary = '检测到可以优化的代码痕迹，建议先按结构和风格进行一次快速复核。'

    return {
        'headline': headline,
        'summary': summary,
        'points': points or ['暂未发现明显静态问题。'],
    }


def calculate_similarity(new_text, existing_texts, filename=''):
    candidates = []
    for index, text in enumerate(existing_texts):
        if text and text.strip():
            candidates.append((index, text))

    if not new_text or not new_text.strip() or not candidates:
        return 0.0, -1

    processed_new_text = normalize_code_text(new_text) if is_code_file(filename) else new_text
    processed_existing_texts = [normalize_code_text(text) if is_code_file(filename) else text for _, text in candidates]

    # 对非代码文本使用字符级 n-gram（对中文/混合文本更鲁棒），代码仍用默认词项分词
    if is_code_file(filename):
        vectorizer = TfidfVectorizer()
    else:
        vectorizer = TfidfVectorizer(analyzer='char_wb', ngram_range=(2, 4))
    all_texts = [processed_new_text] + processed_existing_texts
    matrix = vectorizer.fit_transform(all_texts)
    scores = cosine_similarity(matrix[0:1], matrix[1:]).flatten()

    if scores.size == 0:
        return 0.0, -1

    best_local_index = int(scores.argmax())
    best_score = float(scores[best_local_index] * 100)
    best_original_index = candidates[best_local_index][0]
    return round(best_score, 2), best_original_index


def _is_docx_file(filename):
    """判断文件名是否为 docx 格式。"""
    if not filename:
        return False
    return os.path.splitext(filename)[1].lower() == '.docx'


def _split_paragraphs(text, filename=''):
    """根据文件类型选择合适的段落拆分策略。

    - docx 文件：extract_text_from_file 已按段落用单个 \\n 连接，直接用 \\n 拆
    - 代码文件：按行拆分（每行是一个逻辑单元）
    - txt/pdf 等：按连续空行（\\n\\n）拆分为自然段落
    """
    if not text:
        return []

    if _is_docx_file(filename):
        # docx 提取文本：每个段落就是一行
        return [line.strip() for line in text.split('\n') if line.strip()]

    if is_code_file(filename):
        # 代码文件：按行拆分
        return [line.rstrip() for line in text.split('\n') if line.strip()]

    # 普通文本（txt、pdf 等）：按空行分隔自然段落
    return [p.strip() for p in text.split('\n\n') if p.strip()]


def compare_paragraphs(text_a, text_b, filename=''):
    """对两份文本做段落级相似度分析，用于并排对比报告。

    根据文件类型自动选择段落拆分策略：
    - docx：按行拆分（提取时每行即一个文档段落）
    - 代码文件：按行拆分，预处理时做 normalize_code_text
    - txt/pdf：按空行拆分为自然段落
    对每个段落对计算 TF-IDF 余弦相似度。

    Args:
        text_a: 当前提交的文本内容
        text_b: 相似源头提交的文本内容
        filename: 用于判断文件类型（决定拆分策略和向量化方式）

    Returns:
        list[dict]: 每项包含:
            - index: 段落序号（从 1 开始）
            - text_a: 当前提交的段落文本（截断至 300 字符）
            - text_b: 相似源头的段落文本（截断至 300 字符）
            - similarity: 段落相似度百分比 (0-100)，浮点数
    """
    if not text_a or not text_b:
        return []

    paragraphs_a = _split_paragraphs(text_a, filename)
    paragraphs_b = _split_paragraphs(text_b, filename)

    if not paragraphs_a or not paragraphs_b:
        return []

    is_code = is_code_file(filename)

    # 预处理：代码文件先归一化
    processed_a = [normalize_code_text(p) if is_code else p for p in paragraphs_a]
    processed_b = [normalize_code_text(p) if is_code else p for p in paragraphs_b]

    # 选择向量化策略
    if is_code:
        vectorizer = TfidfVectorizer()
    else:
        vectorizer = TfidfVectorizer(analyzer='char_wb', ngram_range=(2, 4))

    # 取较长的一方作为基准行数
    max_len = max(len(paragraphs_a), len(paragraphs_b))

    results = []
    for i in range(max_len):
        para_a = paragraphs_a[i] if i < len(paragraphs_a) else ''
        para_b = paragraphs_b[i] if i < len(paragraphs_b) else ''
        proc_a = processed_a[i] if i < len(processed_a) else ''
        proc_b = processed_b[i] if i < len(processed_b) else ''

        if not proc_a.strip() or not proc_b.strip():
            similarity = 0.0
        else:
            try:
                matrix = vectorizer.fit_transform([proc_a, proc_b])
                score = float(cosine_similarity(matrix[0:1], matrix[1:2])[0][0] * 100)
                similarity = round(score, 1)
            except Exception:
                similarity = 0.0

        display_a = para_a[:500] + ('…' if len(para_a) > 500 else '')
        display_b = para_b[:500] + ('…' if len(para_b) > 500 else '')

        results.append({
            'index': i + 1,
            'text_a': display_a,
            'text_b': display_b,
            'similarity': similarity,
        })

    return results


# ——— 句子拆分（中英文兼容）———
_SENT_SPLIT_RE = re.compile(r'[。！？；\n](?![」』）\)])|[.!?;]\s+')


def _split_sentences(text):
    """将文本按中文/英文标点拆分为句子。"""
    if not text:
        return []
    raw = _SENT_SPLIT_RE.split(text)
    return [s.strip() for s in raw if s.strip() and len(s.strip()) >= 4]


def _find_shared_sentences(text_a, text_b, filename='', min_similarity=30):
    """找出两份文本中相似度 >= min_similarity 的句子对。

    Returns:
        (shared_pairs, unique_a_indices, unique_b_indices)
        shared_pairs: [(idx_a, idx_b, sentence_a, sentence_b, similarity), ...]
        unique_a_indices: set of indices in text_a with no match
        unique_b_indices: set of indices in text_b with no match
    """
    sentences_a = _split_sentences(text_a)
    sentences_b = _split_sentences(text_b)

    if not sentences_a or not sentences_b:
        return [], set(), set()

    is_code = is_code_file(filename)

    # 向量化
    if is_code:
        vectorizer = TfidfVectorizer()
    else:
        vectorizer = TfidfVectorizer(analyzer='char_wb', ngram_range=(2, 4))

    all_sentences = sentences_a + sentences_b
    matrix = vectorizer.fit_transform(all_sentences)
    matrix_a = matrix[:len(sentences_a)]
    matrix_b = matrix[len(sentences_a):]

    # 对每个 A 句子找最佳匹配 B 句子
    sim_matrix = cosine_similarity(matrix_a, matrix_b)
    matched_b = set()
    matched_a = set()
    shared_pairs = []

    for i in range(len(sentences_a)):
        if sim_matrix[i].size == 0:
            continue
        best_j = int(sim_matrix[i].argmax())
        best_score = float(sim_matrix[i][best_j] * 100)

        if best_score >= min_similarity and len(sentences_a[i]) >= 6:
            shared_pairs.append((
                i, best_j,
                sentences_a[i][:200] + ('…' if len(sentences_a[i]) > 200 else ''),
                sentences_b[best_j][:200] + ('…' if len(sentences_b[best_j]) > 200 else ''),
                round(best_score, 1),
            ))
            matched_a.add(i)
            matched_b.add(best_j)

    unique_a = set(range(len(sentences_a))) - matched_a
    unique_b = set(range(len(sentences_b))) - matched_b

    # 按相似度降序
    shared_pairs.sort(key=lambda x: x[4], reverse=True)

    return shared_pairs, unique_a, unique_b


def build_compare_analysis(text_a, text_b, filename='', overall_similarity=0.0):
    """对两份提交内容做实打实的对比分析。

    分析维度：
    - 共享句子/代码行数量及示例
    - 双方各自独有内容举例
    - 结构对比（字符数、段落/行数、句子数）
    - 代码文件：函数名/导入/类等结构对比

    Returns:
        dict: {
            'shared_count': int,
            'shared_examples': [str],
            'unique_a_count': int,
            'unique_a_examples': [str],
            'unique_b_count': int,
            'unique_b_examples': [str],
            'structure': {
                'chars_a': int, 'chars_b': int,
                'sentences_a': int, 'sentences_b': int,
                'lines_a': int, 'lines_b': int,
            },
            'code_details': dict or None,
        }
    """
    if not text_a or not text_b:
        return None

    shared_pairs, unique_a, unique_b = _find_shared_sentences(text_a, text_b, filename)
    sentences_a = _split_sentences(text_a)
    sentences_b = _split_sentences(text_b)

    structure = {
        'chars_a': len(text_a),
        'chars_b': len(text_b),
        'sentences_a': len(sentences_a),
        'sentences_b': len(sentences_b),
        'lines_a': len([l for l in text_a.split('\n') if l.strip()]),
        'lines_b': len([l for l in text_b.split('\n') if l.strip()]),
    }

    # 共享内容示例（top 5，去重）
    seen = set()
    shared_examples = []
    for _, _, sa, sb, sim in shared_pairs:
        key = sa[:40]
        if key not in seen:
            seen.add(key)
            shared_examples.append(f'「{sa[:80]}」↔ 「{sb[:80]}」({sim:.0f}%)')
        if len(shared_examples) >= 5:
            break

    # 独有内容示例（各取 3 个）
    unique_a_examples = []
    for idx in sorted(unique_a)[:3]:
        s = sentences_a[idx]
        unique_a_examples.append(s[:120] + ('…' if len(s) > 120 else ''))

    unique_b_examples = []
    for idx in sorted(unique_b)[:3]:
        s = sentences_b[idx]
        unique_b_examples.append(s[:120] + ('…' if len(s) > 120 else ''))

    # 代码结构对比
    code_details = None
    if is_code_file(filename):
        code_details = _compare_code_structure(text_a, text_b, filename)

    return {
        'shared_count': len(shared_pairs),
        'shared_examples': shared_examples,
        'unique_a_count': len(unique_a),
        'unique_a_examples': unique_a_examples,
        'unique_b_count': len(unique_b),
        'unique_b_examples': unique_b_examples,
        'structure': structure,
        'overall_similarity': overall_similarity,
        'code_details': code_details,
    }


def _compare_code_structure(text_a, text_b, filename=''):
    """对比两份代码的结构特征。"""
    details = {}
    try:
        tree_a = ast.parse(text_a)
        tree_b = ast.parse(text_b)

        funcs_a = {node.name for node in ast.walk(tree_a) if isinstance(node, ast.FunctionDef)}
        funcs_b = {node.name for node in ast.walk(tree_b) if isinstance(node, ast.FunctionDef)}
        common_funcs = funcs_a & funcs_b
        only_a_funcs = funcs_a - funcs_b
        only_b_funcs = funcs_b - funcs_a

        classes_a = {node.name for node in ast.walk(tree_a) if isinstance(node, ast.ClassDef)}
        classes_b = {node.name for node in ast.walk(tree_b) if isinstance(node, ast.ClassDef)}
        common_classes = classes_a & classes_b

        imports_a = set()
        imports_b = set()
        for node in ast.walk(tree_a):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports_a.add(alias.name.split('.')[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imports_a.add(node.module.split('.')[0])
        for node in ast.walk(tree_b):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports_b.add(alias.name.split('.')[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imports_b.add(node.module.split('.')[0])
        common_imports = imports_a & imports_b

        details = {
            'funcs_a': sorted(funcs_a),
            'funcs_b': sorted(funcs_b),
            'common_funcs': sorted(common_funcs),
            'only_a_funcs': sorted(only_a_funcs),
            'only_b_funcs': sorted(only_b_funcs),
            'common_classes': sorted(common_classes),
            'common_imports': sorted(common_imports),
            'only_a_imports': sorted(imports_a - imports_b),
            'only_b_imports': sorted(imports_b - imports_a),
        }
    except SyntaxError:
        details = {'parse_error': True}

    return details
