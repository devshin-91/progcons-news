"""Run a single trusted module in its own process. Internal entrypoint."""
import importlib
import json
import sys
from pathlib import Path
from secpipe.common import private_json, result

def main():
    module, config_file, directory, output = sys.argv[1:]
    config = json.loads(Path(config_file).read_text())
    try:
        check = importlib.import_module('secpipe.modules.' + module).check
        answer = check(config, Path(directory))
    except FileNotFoundError:
        answer = result('ERROR', '필수 파일 또는 명령을 찾을 수 없음')
    except PermissionError:
        answer = result('ERROR', '조회 권한 부족')
    except Exception as exc:
        answer = result('ERROR', '점검 실행 오류: ' + type(exc).__name__)
    private_json(Path(output), answer)

if __name__ == '__main__':
    main()
