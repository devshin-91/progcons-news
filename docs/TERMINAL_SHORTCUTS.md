# `poc` 터미널 바로가기 (Ubuntu Bash·Windows PowerShell)

`poc`을 입력하면 프로젝트 폴더로 이동하고 **현재 터미널의** Python 가상환경을 활성화한다. 프로젝트 경로와 가상환경 폴더 이름을 실제 설치에 맞게 바꾼다. 압축 파일 속 가상환경을 운영체제 간에 복사하지 말고 각 PC에서 새로 만든다.
터미널 프롬프트에 이미 `(venv)`가 표시된다면 가상환경은 활성화된 상태다.
폴더가 `venv`인데 `.venv`의 활성화 파일을 실행하면 파일을 찾지 못한다.

## Ubuntu Bash

프로젝트가 `~/progcons-news-poc`, 가상환경이 `venv`인 예시다. `ls "$HOME/progcons-news-poc/venv/bin/activate"`로 먼저 확인한다.

`~/poc.sh`에 저장한다.

```bash
project="$HOME/progcons-news-poc"
activate="$project/venv/bin/activate"

if [ ! -f "$activate" ]; then
    printf 'Virtual environment not found: %s\n' "$activate" >&2
    return 1
fi
cd "$project" || return 1
source "$activate"
```

`~/.bashrc` 끝에 다음을 추가한다.

```bash
alias poc='source "$HOME/poc.sh"'
```

`source ~/.bashrc` 후 `poc`을 실행한다. `./poc.sh`는 별도의 셸을 시작하므로 원래 터미널의 폴더·가상환경이 바뀌지 않는다. 경로가 다른 EC2에서는 `project`를 수정한다.

## Windows PowerShell

프로젝트 폴더에서 `(Get-Location).Path`로 **실제 전체 경로**를 확인하고 `Test-Path .\venv\Scripts\Activate.ps1`, `Test-Path .\.venv\Scripts\Activate.ps1`로 가상환경 위치를 확인한다. `notepad $PROFILE`로 PowerShell 프로필을 열기 전에는 필요 시 `New-Item -ItemType Directory -Path (Split-Path -Parent $PROFILE) -Force | Out-Null`을 실행한다.

프로필에 다음 함수를 추가하고 `$project`만 실제 프로젝트 폴더 경로로 고친다.

```powershell
function poc {
    $project = 'C:\path\to\actual\project'

    if (-not (Test-Path -LiteralPath $project -PathType Container)) {
        Write-Error "Project folder not found: $project"
        return
    }
    $activate = @(
        (Join-Path $project 'venv\Scripts\Activate.ps1')
        (Join-Path $project '.venv\Scripts\Activate.ps1')
    ) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
        Select-Object -First 1
    if (-not $activate) {
        Write-Error "Windows virtual environment not found in: $project"
        return
    }

    Set-Location -LiteralPath $project
    . $activate
}
```

저장 후 `. $PROFILE`과 `poc`을 실행한다. Windows의 `cmd.exe`에는 이 PowerShell 함수가 적용되지 않는다. `$project`가 전체 경로라면 `Join-Path $HOME 'C:\...'`로 다시 합치지 않는다. Windows용 가상환경이 없다면 프로젝트 폴더에서 `py -m venv venv`를 실행하고 [설치 안내](../README_OPERATIONS.md#한-서버에서-시작하기)의 의존성을 설치한다.

`pwd`/`Get-Location`, `python --version`, `echo "$VIRTUAL_ENV"`/`$env:VIRTUAL_ENV`로 확인한다. `deactivate`는 가상환경만 끄며 폴더를 이전 위치로 돌리지 않는다. `poc`이 이전 설정대로 동작하면 Bash는 `source ~/.bashrc`, PowerShell은 `. $PROFILE`을 다시 실행한다.
