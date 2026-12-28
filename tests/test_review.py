import pytest
from test_research_question import count
@pytest.mark.parametrize('name,unit',[('Metformin HCl 500 MG Oral Tablet','%'),('Metformin 500MG Oral Tablet','%'),('Metformin 500 MG Oral Tablet','percent')])
def test_variants(data,build,name,unit):
    data.matching_patient('sample')
    data.rows['medications'][0]['DESCRIPTION']=name
    data.rows['observations'][0]['UNITS']=unit
    assert count(build(data)[1])==1

def test_comment(data,build):
    data.matching_patient('sample')
    data.lab('sample','DOB: 1960-05-20',TYPE='text',unit='')
    assert build(data)[1].execute("select count(*) from observations where value_text like '%1960-05-20%'").fetchone()[0]==0

def test_numeric(data,build):
    data.matching_patient('44054006')
    assert count(build(data)[1])==1
