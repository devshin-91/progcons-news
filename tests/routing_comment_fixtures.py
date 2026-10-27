import json
from datetime import UTC, datetime

from progcons.analysis_schemas import CommentBatchAnalysisOutput
from progcons.db import session_scope
from progcons.gpt_client import OpenAIResponsesGPT
from progcons.models import Article, Topic, TopicArticle


def options(ids=(12001,12002)):
    return {'model':'gpt-6-luna','max_output_tokens':1024,
        'input':[{'role':'system','content':'classify'},{'role':'user','content':json.dumps(
            {'comments':[{'comment_id':i,'body':'test'} for i in ids]})}],
        'text':OpenAIResponsesGPT._format(CommentBatchAnalysisOutput)}

def response(ids):
    return {'status':'completed','output_text':json.dumps({'results':[
        {'comment_id':i,'issue_relevance':1.0,'orientation':'neutral','confidence':1.0,
         'target':'test','stance':'unclear','theme':'test','keywords':[],
         'hostility_level':0,'personal_insult_level':0,'group_attack_level':0,'threat_level':0} for i in ids]})}
