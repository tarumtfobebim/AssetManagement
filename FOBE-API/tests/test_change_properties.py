import pytest
from mapping_change_detection import compare_sources
from storage.change_properties import differences

@pytest.mark.parametrize('field', ['ifc_name','ifc_type','ifc_description','ifc_object_type','ifc_tag'])
def test_ifc_properties_mapped(field):
    before={'ifc_global_id':'g', field:'old'}; after={**before, field:'new'}
    result=compare_sources({'ifc':before,'itemit':{}},{'ifc':after,'itemit':{}},{'ifc':True,'itemit':True})
    assert [x['field'] for x in result['changes']] == [field]

@pytest.mark.parametrize('field', ['name','serial','description','type','current_location','archived'])
def test_itemit_properties_mapped(field):
    before={field:False if field=='archived' else 'old'}; after={field:True if field=='archived' else 'new'}
    result=compare_sources({'ifc':{},'itemit':before},{'ifc':{},'itemit':after},{'ifc':True,'itemit':True})
    assert [x['field'] for x in result['changes']] == [field]

def test_excluded_fields_and_collection_normalization():
    assert not differences('ifc',{'model_key':'black','ifc_global_id':'g','ifc_name':'A'},{'model_key':'white','ifc_global_id':'h','ifc_name':'A'})
    assert not differences('itemit',{'id':'a','createdAt':'old','name':'A'},{'id':'b','createdAt':'new','name':'A'})
    a={'collection_memberships':[{'id':'1','name':'A','source':'one'},{'id':'2','name':'B'}]}; b={'collection_memberships':[{'id':'2','name':'B'},{'id':'1','name':'A','source':'two'}]}
    assert not differences('itemit',a,b)
    b['collection_memberships'][0]['name']='C'
    assert list(differences('itemit',a,b)) == ['collections']
