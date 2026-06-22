import sys
from pathlib import Path
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from app import app
name='grade/statistics.html'
try:
    src, filename, uptodate = app.jinja_env.loader.get_source(app.jinja_env, name)
    print('TEMPLATE_FILENAME:' + filename)
    print('---FILE HEAD---')
    print('\n'.join(src.splitlines()[:60]))
except Exception as e:
    print('ERROR:', e)
    
from flask import render_template
try:
    ctx = app.test_request_context('/grade/statistics/1')
    ctx.push()
    rendered = render_template(name, assignment_id=1, statistics={'assignment_title':'','submission_count':0,'average_score':0,'max_score':0,'min_score':0,'score_labels':['0-59'],'score_values':[0],'similarity_labels':['0-30%'],'similarity_values':[0]}, course_options=[], assignment_options=[], selected_course_id=None, selected_course_name='', selected_assignment_id=1, selected_assignment_title='测试作业')
    print('\n---RENDER_OK (first 200 chars)---')
    print(rendered[:200])
    ctx.pop()
except Exception as e:
    print('RENDER_ERROR:', e)
