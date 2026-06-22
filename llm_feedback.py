"""LLM 辅助反馈模块。

通过 OpenAI 兼容接口调用大语言模型，结合学生提交内容、相似度检测结果
和代码静态检查结果，生成更有针对性的 AI 辅助批改建议。

注意：
- 此模块为可选增强功能。未配置 LLM_API_KEY 时返回 None，系统回退到规则引擎。
- AI 建议仅供参考，最终由教师确认并决定是否采纳。
"""

import json
import logging
import os

logger = logging.getLogger(__name__)

# 提交内容的最大字符数（避免 token 超限）
MAX_CONTENT_CHARS = 4000


def _truncate_content(text: str, max_chars: int = MAX_CONTENT_CHARS) -> str:
    """截断过长文本，在中间标注省略。"""
    if not text:
        return ''
    if len(text) <= max_chars:
        return text
    half = max_chars // 2
    return text[:half] + '\n\n... [内容过长，已省略中间部分] ...\n\n' + text[-half:]


def _build_text_similarity_prompt(submission_dict: dict, suggestion_context: dict) -> dict:
    """构造文本相似度模式的 LLM 请求消息。

    返回: {'system': str, 'user': str}
    """
    system_prompt = (
        '你是一位经验丰富的大学课程助教，正在协助教师批改学生提交的作业/实验报告。'
        '你的任务是：根据学生提交的文本内容、系统检测到的相似度信息，生成一份简洁、'
        '有建设性的批改参考建议。\n\n'
        '要求：\n'
        '1. 分析学生提交内容的完成度、论述逻辑和规范性\n'
        '2. 结合相似度数据，指出可能存在的原创性问题，但不直接下结论\n'
        '3. 给出具体、可操作的改进建议\n'
        '4. 输出必须是严格的 JSON 格式，不要包含任何其他文字\n\n'
        '输出 JSON 结构：\n'
        '{"headline": "简短标题（10字以内）", '
        '"summary": "一段话总结（30-80字），包含内容评价和相似度提醒", '
        '"points": ["具体建议1", "具体建议2", "具体建议3"]}\n\n'
        '注意：语气要客观专业，避免直接指责学生抄袭，而是提醒教师注意核查。'
    )

    content = _truncate_content(submission_dict.get('content_text', ''))
    similarity = submission_dict.get('similarity_score', 0)
    similar_student = submission_dict.get('similar_to_student', '')

    user_prompt = (
        f'请分析以下学生提交内容并给出批改参考建议：\n\n'
        f'--- 学生提交内容 ---\n{content}\n--- 内容结束 ---\n\n'
        f'相似度检测信息：\n'
        f'- 与历史提交的相似度：{similarity:.1f}%\n'
    )
    if similar_student:
        user_prompt += f'- 最相似源头：{similar_student} 的提交\n'

    user_prompt += '\n请根据上述信息，输出 JSON 格式的批改参考建议。'

    return {'system': system_prompt, 'user': user_prompt}


def _build_code_analysis_prompt(submission_dict: dict, suggestion_context: dict) -> dict:
    """构造代码静态检查模式的 LLM 请求消息。

    返回: {'system': str, 'user': str}
    """
    system_prompt = (
        '你是一位经验丰富的编程课程助教，正在协助教师批改学生提交的代码作业。'
        '你的任务是：根据学生提交的代码、系统静态分析结果和相似度信息，生成一份'
        '简洁、有建设性的代码批改参考建议。\n\n'
        '要求：\n'
        '1. 分析代码结构、逻辑、风格和规范性\n'
        '2. 结合相似度数据和静态检查结果，指出需要关注的问题\n'
        '3. 给出具体、可操作的改进建议\n'
        '4. 输出必须是严格的 JSON 格式，不要包含任何其他文字\n\n'
        '输出 JSON 结构：\n'
        '{"headline": "简短标题（10字以内）", '
        '"summary": "一段话总结（30-80字），包含代码质量评价和相似度提醒", '
        '"points": ["具体建议1", "具体建议2", "具体建议3"]}\n\n'
        '注意：语气客观专业，侧重代码质量本身，相似度信息仅作为辅助参考。'
    )

    content = _truncate_content(submission_dict.get('content_text', ''))
    similarity = submission_dict.get('similarity_score', 0)
    similar_student = submission_dict.get('similar_to_student', '')
    static_points = suggestion_context.get('static_points', [])

    user_prompt = (
        f'请分析以下学生代码并给出批改参考建议：\n\n'
        f'--- 学生代码 ---\n{content}\n--- 代码结束 ---\n\n'
        f'系统静态检查结果：\n'
    )
    if static_points:
        for pt in static_points:
            user_prompt += f'- {pt}\n'
    else:
        user_prompt += '- 未发现明显静态问题\n'

    user_prompt += f'\n相似度检测信息：\n- 与历史提交的相似度：{similarity:.1f}%\n'
    if similar_student:
        user_prompt += f'- 最相似源头：{similar_student} 的提交\n'

    user_prompt += '\n请根据上述信息，输出 JSON 格式的代码批改参考建议。'

    return {'system': system_prompt, 'user': user_prompt}


class LlmFeedbackClient:
    """LLM 反馈客户端，封装 OpenAI 兼容 API 调用。"""

    def __init__(self, app=None):
        self.api_key = None
        self.base_url = None
        self.model = None
        self.timeout = 30  # 超时秒数
        if app:
            self.init_app(app)

    def init_app(self, app):
        """从 Flask 应用配置中读取 LLM 参数。"""
        self.api_key = app.config.get('LLM_API_KEY') or os.environ.get('LLM_API_KEY')
        self.base_url = app.config.get('LLM_BASE_URL') or os.environ.get('LLM_BASE_URL')
        self.model = app.config.get('LLM_MODEL') or os.environ.get('LLM_MODEL', 'gpt-4o-mini')
        self.timeout = int(app.config.get('LLM_TIMEOUT') or os.environ.get('LLM_TIMEOUT', 30))
        if self.api_key:
            logger.info('LLM 反馈模块已启用，模型: %s', self.model)
        else:
            logger.info('未配置 LLM_API_KEY，LLM 反馈模块未启用，将使用规则引擎。')

    @property
    def enabled(self) -> bool:
        """是否已配置 API Key 并可用。"""
        return bool(self.api_key)

    def generate_suggestion(self, submission_dict: dict, suggestion_context: dict) -> dict | None:
        """调用 LLM 生成批改辅助建议。

        Args:
            submission_dict: 由 submission_to_dict() 生成的提交数据字典。
            suggestion_context: 包含分析模式标签、静态检查结果等的上下文字典。

        Returns:
            成功时返回 {'headline', 'summary', 'points'}，失败时返回 None。
        """
        if not self.enabled:
            return None

        mode_label = suggestion_context.get('mode_label', '文本相似度')

        try:
            # 延迟导入，避免未安装 openai 时启动报错
            from openai import OpenAI
        except ImportError:
            logger.warning('openai 包未安装，无法使用 LLM 反馈。请执行: pip install openai')
            return None

        if mode_label == '代码静态检查':
            messages = _build_code_analysis_prompt(submission_dict, suggestion_context)
        else:
            messages = _build_text_similarity_prompt(submission_dict, suggestion_context)

        client_kwargs = {'api_key': self.api_key, 'timeout': self.timeout, 'max_retries': 1}
        if self.base_url:
            client_kwargs['base_url'] = self.base_url

        try:
            client = OpenAI(**client_kwargs)
            response = client.chat.completions.create(
                model=self.model,
                messages=[
                    {'role': 'system', 'content': messages['system']},
                    {'role': 'user', 'content': messages['user']},
                ],
                temperature=0.3,
                max_tokens=500,
                response_format={'type': 'json_object'},
            )
        except Exception as exc:
            logger.warning('LLM API 调用失败: %s，回退到规则引擎。', exc)
            return None

        raw_text = response.choices[0].message.content or ''
        return _parse_llm_response(raw_text)


def _parse_llm_response(raw_text: str) -> dict | None:
    """解析 LLM 返回的 JSON 响应。

    尽量容错：尝试从可能包含 markdown 代码块的文本中提取 JSON。
    """
    if not raw_text:
        return None

    text = raw_text.strip()

    # 处理可能包裹在 ```json ... ``` 中的情况
    if text.startswith('```'):
        lines = text.splitlines()
        # 去掉首行 ```json 和末行 ```
        if len(lines) >= 3:
            text = '\n'.join(lines[1:-1])
        else:
            text = text.strip('`')

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        logger.warning('LLM 返回内容无法解析为 JSON，原始文本前200字符: %s', raw_text[:200])
        return None

    headline = str(data.get('headline', 'AI 辅助建议')).strip()
    summary = str(data.get('summary', '')).strip()
    points = data.get('points', [])

    if not isinstance(points, list):
        points = [str(points)]

    points = [str(p).strip() for p in points if p]
    points = points[:5]  # 最多保留 5 条建议

    if not headline:
        headline = 'AI 辅助建议'
    if not summary:
        summary = 'AI 已生成建议，请结合提交内容进行确认。'
    if not points:
        points = ['建议教师结合提交内容和相似度数据综合评判。']

    return {
        'headline': headline,
        'summary': summary,
        'points': points,
    }


# 模块级单例，由 app.py 在启动时初始化
llm_client = LlmFeedbackClient()


def generate_ai_suggestion(submission_dict: dict, suggestion_context: dict) -> dict | None:
    """供外部调用的便捷函数。

    返回 AI 建议 dict，或 None（回退规则引擎）。
    """
    return llm_client.generate_suggestion(submission_dict, suggestion_context)
