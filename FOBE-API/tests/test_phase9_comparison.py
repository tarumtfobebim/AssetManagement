from copy import deepcopy
import pytest
from mapping_change_detection import compare_sources
from storage.change_properties import differences

@pytest.mark.parametrize('source,field', [('ifc','ifc_description'),('ifc','ifc_object_type'),('itemit','description')])
def test_optional_absence(source, field):
    for a,b in [(None,''),('  ',None),('\t','')]: assert not differences(source,{field:a},{field:b})
    assert differences(source,{field:'x'},{field:'X'})
    assert differences(source,{field:'x'},{field:' x '})
    assert not differences(source,{}, {field:'new'})

def test_types_and_classification():
    assert differences('itemit',{'archived':False},{'archived':0})
    assert differences('itemit',{'serial':''},{'serial':None})
    assert differences('itemit',{'current_location':'A'},{'current_location':' A '})
    assert not differences('ifc',{'ifc_classification':'A'},{'ifc_classification':'B'})

def test_collections():
    a={'collection_memberships':[{'id':'1','name':'A'},{'id':'2','name':'B'}]}
    assert not differences('itemit',a,{'collection_memberships':[{'id':'2','name':'B'},{'id':'1','name':'A'},{'id':'1','name':'A'}]})
    assert differences('itemit',a,{'collection_memberships':[{'id':'1','name':'A'}]})
    assert differences('itemit',a,{'collection_memberships':[{'id':'1','name':'Renamed'},{'id':'2','name':'B'}]})
    assert not differences('itemit',a,{'collection_memberships':[{}]})
    assert not differences('itemit',{'collections':['A','B']},a)

def test_accumulation_reversion_and_snapshot():
    base={'ifc':{'ifc_description':'A'},'itemit':{'name':'A'}}; original=deepcopy(base)
    def check(ifc,item,prior=None): return compare_sources(base,{'ifc':{'ifc_description':ifc},'itemit':{'name':item}},{'ifc':True,'itemit':True},'PENDING_VERIFICATION',prior or [])
    b=check('B','A'); c=check('C','B',b['changes'])
    assert [(x['previous'],x['latest']) for x in c['changes']] == [('A','C'),('A','B')]
    partial=check('A','B',c['changes']); assert len(partial['changes']) == 1 and partial['status']=='PENDING_VERIFICATION'
    done=check('A','A',partial['changes']); assert done['changes']==[] and done['status']=='VERIFIED'
    assert base == original

def test_unknown_unavailable_restoration_and_obsolete_classification():
    base={'ifc':{'ifc_name':'A','ifc_classification':'OLD'},'itemit':{'name':'A'}}
    latest={'ifc':{'ifc_name':'A','ifc_classification':'NEW'},'itemit':{'name':'A'}}
    pending=[{'source':'ifc','field':'ifc_name','type':'MODIFIED','previous':'A','latest':'B'}]
    unknown={'ifc':{},'itemit':{'name':'A'}}
    assert compare_sources(base,unknown,{'ifc':True,'itemit':True},'PENDING_VERIFICATION',pending)['changes']==pending
    assert compare_sources(base,unknown,{'ifc':False,'itemit':True},'PENDING_VERIFICATION',pending)['status']=='PENDING_VERIFICATION'
    assert compare_sources(None,latest,{'ifc':True,'itemit':True},'PENDING_VERIFICATION',pending)['status']=='BASELINE_REQUIRED'
    assert compare_sources(base,latest,{'ifc':True,'itemit':True},'PENDING_VERIFICATION',[],['ifc'])['status']=='PENDING_VERIFICATION'
    old=[{'source':'ifc','field':'ifc_classification','type':'MODIFIED','previous':'OLD','latest':'NEW'}]
    assert compare_sources(base,latest,{'ifc':True,'itemit':True},'PENDING_VERIFICATION',old)['status']=='VERIFIED'
    assert compare_sources(base,latest,{'ifc':False,'itemit':True},'PENDING_VERIFICATION',old)['status']=='PENDING_VERIFICATION'
