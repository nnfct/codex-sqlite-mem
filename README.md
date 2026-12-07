# codex-sqlite-mem

**한국어** · [English guide](README.en.md)

Codex 대화를 내 기기의 SQLite에 색인합니다. 새 세션에서 “지난번에 왜 그렇게 결정했지?”라고 물으면, Codex가 이전 발언을 검색하고 필요한 앞뒤 맥락만 읽을 수 있습니다. 수집과 검색에는 API 키, 모델, 임베딩 서버가 필요 없습니다.

A local SQLite session index for Codex. Give your coding agent this repository URL and ask it to install the index on the machine where you use Codex. The installer verifies the release, indexes your existing sessions, and sets up automatic recall. Python 3.9+ with SQLite is required. The CLI command is `codex-recall`.

## 에이전트로 설치

로컬 파일과 터미널을 사용할 수 있는 에이전트에게 그대로 보내세요.

> https://github.com/nnfct/codex-sqlite-mem 이 세션 인덱스를 내 기기에 설치하고, 이전 대화 검색에 쓸 수 있게 해 줘.

![codex-sqlite-mem 설치 전후. 원본 로그에서 찾던 질문과 답을 로컬 SQLite에서 조회합니다.](docs/images/session-recall-before-after.webp?brand=codex-sqlite-mem)

직접 설치할 때는 저장소를 받은 뒤 한 번 실행합니다.

```sh
git clone https://github.com/nnfct/codex-sqlite-mem.git
cd codex-sqlite-mem
python3 install.py
```

Windows에서는 마지막 줄을 `py -3 install.py`로 실행합니다. 설치기는 고정된 버전의 GitHub Release에서 실행 파일과 SHA-256 체크섬을 받아 검증합니다. 첫 색인이 끝나면 세션 파일 수, 메시지 수, DB 용량과 자동 수집 방식을 표시합니다. 다음 Codex 세션부터 과거 결정·수정 사항을 찾을 때 사용할 짧은 스킬이 등록됩니다.

## 설치 전후 비교

![codex-sqlite-mem 설치 전후 비교표. 데모 질문 검색은 64토큰에서 18토큰으로, 질문과 답변 조회는 130토큰에서 44토큰으로 줄었습니다.](docs/images/codex-sqlite-mem-comparison.png)

공개 데모의 같은 질문과 답변으로 측정했습니다. 설치 전에는 원본 JSONL에서 `rg -F`로 질문을 찾고 `-C 1`로 답까지 읽었습니다. 설치 후에는 `codex-recall search`와 `context`로 같은 발언을 읽었습니다. 수치는 각 명령이 반환한 텍스트의 UTF-8 바이트와 `o200k_base` 토큰 수입니다.

## 설치 전 체험

저장소를 받은 폴더에서 `python3 -m codex_recall demo`를 실행하면 개인 기록 없이 검색 결과를 볼 수 있습니다. 아래는 합성 대화 두 건을 SQLite에 넣고 같은 파일을 한 번 더 확인한 실제 출력입니다. 검색으로 찾은 질문과 바로 다음 답변이 같은 세션에서 함께 나옵니다.

```text
Demo | 2 messages indexed | 0 files reprocessed on repeat | 155 UTF-8 bytes returned
Session rollout-sample
*#1 2026-01-01 user What did we decide about offline search?
#2 2026-01-01 assistant Use SQLite so the notebook works on the train.
```

## 실제 사용

`~/.local/bin`이 PATH에 있으면 다음처럼 쓸 수 있습니다. 그 외에는 macOS·Linux에서 `~/.local/bin/codex-recall`, Windows PowerShell에서 `py -3 "$HOME/.local/bin/codex-recall.pyz"`로 호출합니다. 설치된 스킬은 절대 경로를 사용합니다.

```sh
codex-recall search '오프라인 검색'
codex-recall context 42              # 검색 결과의 메시지 ID
codex-recall status                  # 현재 색인의 메시지 수와 크기
codex-recall demo                    # 개인 기록이 없어도 임시 예제로 체험
```

검색 결과는 최신순으로 메시지 ID·날짜·발화자·일치 문구를 보여줍니다. `context`는 선택한 발언에 `*`를 붙이고 같은 세션의 앞뒤 발언을 시간순으로 표시합니다. 보통 검색 한 번이면 끝나고, 판단 근거가 더 필요할 때만 맥락을 엽니다. `search --other-sessions`는 Codex가 현재 스레드 ID를 제공할 때 그 세션을 제외합니다.

| 동작 | 기본값 |
| --- | --- |
| 백그라운드 수집 | 로그인한 macOS의 launchd 또는 Linux/WSL의 systemd 사용자 타이머로 약 15초마다 확인 |
| 조회 시 수집 | 검색·맥락 조회 전에 새로 기록된 내용 반영. 사용자 타이머가 없는 환경과 Windows에서도 동작 |
| 검색 출력 | 최근 일치 항목 최대 4개, 합계 1,024 UTF-8 바이트 |
| 맥락 출력 | 선택한 발언과 앞뒤 1개씩, 합계 2,048 UTF-8 바이트 |

출력 한도에는 라벨과 줄바꿈도 포함됩니다. `--max-bytes`로 조회별 예산을 바꿀 수 있습니다. 예를 들어 `codex-recall context 42 --radius 2 --max-bytes 4096`은 최대 다섯 발언을 4 KiB 안에서 읽습니다. UTF-8 바이트는 실측 가능한 출력 예산이며 실제 입력 토큰 수는 모델에 따라 달라집니다. 인덱스의 내용은 검색을 요청할 때만 반환됩니다. 검색은 대소문자를 접어 비교하는 부분 문자열 방식입니다. 표현이 달라지면 당시 사용한 프로젝트명이나 짧은 문구로 다시 찾으세요.

## 저장 위치와 관리

기본 입력은 `$CODEX_HOME/sessions` 또는 `~/.codex/sessions` 아래 `rollout-*.jsonl`입니다. 인덱스에는 사용자와 어시스턴트가 나눈 텍스트를 담고, 도구 출력·내부 지침·추론·서브에이전트 로그는 제외합니다. 원본이 사라져도 이미 색인한 대화는 DB에 남습니다. 이는 기기 안에 추가로 만들어지는 평문 사본입니다.

| 환경 | 기본 DB |
| --- | --- |
| macOS | `~/Library/Application Support/codex-recall/messages.sqlite3` |
| Linux / WSL | `$XDG_DATA_HOME/codex-recall/messages.sqlite3` (기본 `~/.local/share/codex-recall/`) |
| Windows | `%LOCALAPPDATA%\codex-recall\messages.sqlite3` |

로그인이 없는 서버처럼 조회할 때만 갱신할 환경은 처음 설치할 때 `python3 install.py --on-demand`를 사용하세요. 다른 세션 폴더를 쓸 때는 전용 DB를 함께 지정합니다. 스킬과 타이머에는 이 경로가 저장됩니다. 직접 조회할 때도 같은 두 옵션을 명령 앞에 붙입니다.

```sh
python3 install.py --sessions "/path/to/sessions" --db "/path/to/index/messages.sqlite3"
codex-recall --sessions "/path/to/sessions" --db "/path/to/index/messages.sqlite3" search '오프라인'
```

자동 수집과 스킬은 `codex-recall teardown`으로 해제할 수 있습니다. 이때 세션 원본과 DB는 보존됩니다. 스킬은 `~/.agents/skills/codex-recall/SKILL.md`에 설치됩니다. 스케줄러를 바꿀 때는 먼저 `teardown`을 실행한 뒤 원하는 모드로 설치하세요. 인터넷 연결은 출시 파일을 내려받을 때 사용합니다. 이후 색인과 검색은 오프라인으로 작동합니다.

## Development and releases

```sh
python3 -m unittest discover -s tests -v
python3 scripts/build.py
python3 dist/codex-recall.pyz demo
```

The release is a standalone Python zipapp with no third-party runtime dependencies. For an offline install, place both release assets in one directory and run `python3 install.py --from-dir /path/to/assets`. Maintainers can publish from a clean checkout of a pushed version tag with `python3 scripts/release.py v0.1.1`. The release command runs the tests, builds the assets, and downloads them again to verify their bytes.

[Download the latest release](https://github.com/nnfct/codex-sqlite-mem/releases/latest)
