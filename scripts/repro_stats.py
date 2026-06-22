import sys
from pathlib import Path
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))

from app import app, AUTH_STORE
from models import db, User, Course, Assignment

TAB_ID = 'test-tab-1234'

with app.app_context():
    # reset db to known state
    from models import init_db
    init_db(app, reset=True)

    # create teacher user
    teacher = User(username='teacher1', password='pass', role='teacher')
    db.session.add(teacher)
    db.session.commit()

    # create course and assignment
    course = Course(name='测试课程', teacher_id=teacher.id)
    db.session.add(course)
    db.session.commit()

    assignment = Assignment(course_id=course.id, title='测试作业')
    db.session.add(assignment)
    db.session.commit()

    # set auth store for tab
    AUTH_STORE[TAB_ID] = {'user_id': teacher.id, 'username': teacher.username, 'role': teacher.role}

    # use test client to request statistics
    client = app.test_client()
    url = f'/grade/statistics/{assignment.id}?tab_id={TAB_ID}'
    resp = client.get(url)
    print('STATUS:', resp.status_code)
    data = resp.get_data(as_text=True)
    print('LENGTH:', len(data))
    print('\n---SNIPPET---\n')
    print(data[:1500])
