"""清除除用户账号外的所有数据（提交、批改日志、作业、课程、AI 缓存）。

运行方式：从项目根目录执行 python scripts/clear_data.py
"""

import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import app, db
from models import Submission, FeedbackLog, Assignment, Course

with app.app_context():
    FeedbackLog.query.delete()
    Submission.query.delete()
    Assignment.query.delete()
    Course.query.delete()
    db.session.commit()
    print("All data except users cleared successfully.")
