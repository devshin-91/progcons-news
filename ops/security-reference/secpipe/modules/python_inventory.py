import json
from pathlib import Path
import subprocess
from secpipe.common import command, result

ROOT=Path(__file__).resolve().parents[2]

def check(c, out):
    checked=subprocess.run([c['python'],'-m','pip','check'],capture_output=True,text=True,timeout=45)
    command([c['python'],str(ROOT/'vendor/export_python_sbom.py'),'--output',str(out/'python-sbom.cdx.json')],30)
    bom=json.loads((out/'python-sbom.cdx.json').read_text())
    n=len(bom['components'])
    if n==0:
        return result('ERROR','Python 설치 패키지 인벤토리가 비어 있음')
    return result('PASS' if checked.returncode==0 else 'FAIL','Python 의존성 일관성·설치 패키지 SBOM 생성',
                  {'pip_check_exit':checked.returncode,'component_count':n,'sbom':'python-sbom.cdx.json',
                   'limits':'이 모듈의 PASS는 취약점 0건을 의미하지 않음'})
