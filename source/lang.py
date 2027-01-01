"""English for everything the user reads. The Korean text in the code is the key; {} stands for a value.

tr() gives the text back unchanged in Korean. test_lang checks that no text in the code is missing here.
"""
import re

EN = {
    # what a kit lost
    '필터 애프터터치': 'Filter aftertouch', '필터 엔벌로프 벨로시티': 'Filter envelope velocity', '필터 어택 벨로시티': 'Filter attack velocity',
    '샘플 지연': 'Sample delay', 'LFO 음정 폭': 'LFO pitch depth', 'LFO 필터 폭': 'LFO filter depth', 'LFO Random 모양': 'LFO Random shape',
    'LFO 속도': 'LFO rate', 'LFO 박자 1/16D': 'LFO rate 1/16D', '휠 LFO 일부': 'Part of the wheel LFO',
    '랜덤': 'Random', '포르타멘토': 'Portamento', 'Lo-Fi 일부': 'Part of Lo-Fi', '리버브 게이트': 'Reverb gate', 'AIR Filter 드라이브': 'AIR Filter drive', 'AIR Talk Box 모음': 'AIR Talk Box vowel',
    '필터 스윕 폭': 'Filter sweep depth', '딜레이 박자': 'Delay time', 'Filter Gate 패턴 세기': 'Filter Gate step levels', 'Filter Gate 엔벌로프': 'Filter Gate envelope',
    '벨로시티 모듈레이션': 'Velocity modulation', '패턴 세기': 'step levels', '엔벌로프': 'envelope',
    'BB (필터 {})': 'BB (filter {})', '필터 {}': 'Filter {}', '킷 전체': 'Whole kit',
    # and why
    '아직 옮기지 않아서 뺌': 'left out, not converted yet', '벨로시티 100 기준으로 고정': 'fixed at velocity 100',
    '늦게 시작하는 레이어를 바로 시작함': 'the late layer starts right away', 'Live 한계인 7반음까지만 옮김': 'only up to 7 semitones, the limit in Live',
    'Live 한계까지만 옮김': 'only up to the limit in Live', '가장 가까운 Sample & Hold로 옮김': 'replaced by Sample & Hold, the closest shape',
    'Live 한계인 30 Hz로 옮김': 'set to 30 Hz, the limit in Live', '가까운 1/8T로 바꿈': 'replaced by 1/8T, the closest in Live',
    'Live 휠은 두 곳만 움직여서 약한 쪽을 뺌': "Live's wheel moves only two targets, so the weaker one is left out",
    '드라이브는 빼고 옮김': 'converted without the drive', '약하게 칠 때 모음이 바뀌는 것만 뺌': 'only the vowel change of soft notes is left out',
    'MPC에서도 패드로 누를 때만 움직여서 뺌': 'left out, in MPC only pad pressure moves it too', 'MPC 터치 화면 전용이라 뺌': 'left out, it needs the MPC touch screen',
    '클립, 정류, 노이즈, LFO, 엔벨로프는 빼고 옮김': 'converted without clip, rectify, noise, LFO and envelope', 'Live 리버브로 비슷하게 옮김': 'replaced by a similar Live reverb',
    '게이트는 빼고 리버브만 옮김': 'converted without its gate', 'Live에 없는 길이라 절반이나 두 배로 옮김': 'Live has no such length, so it is halved or doubled',
    '모든 스텝을 같은 세기로 옮김': 'all steps have the same level', '신호를 줄 패드가 없어서 뺌': 'left out, no pad feeds it',
    'Live로 옮길 수 없어서 뺌': 'left out, Live has no counterpart', 'WAV 파일이 없어서 비움': 'WAV file missing, left empty',
    '비슷한 Live 필터가 없어서 끔': 'turned off, Live has no similar filter', '프리뷰': 'Preview', '만들지 못함: {}': 'could not be made: {}',
    # kits that cannot be converted
    '엔벌로프 범위 오류 {}': 'Envelope out of range: {}', '{} · OneShot={} · TriggerMode={} 미지원': '{} · OneShot={} · TriggerMode={} is not supported',
    '{} · 서스테인 범위 오류 {}': '{} · Sustain out of range: {}', '지원하지 않는 샘플 · {}': 'Unsupported sample · {}',
    'XPM 파일과 출력 레벨을 확인해 줘': 'Please check the XPM file and the output level', '압축 XPM · MPC 3 형식 미지원': 'Compressed XPM · the MPC 3 format is not supported yet',
    'XPM Program 정보 없음': 'No program in this XPM', '{} · XML Drum만 지원': '{} · only drum and keygroup programs are supported', ' · XML Drum만 지원': ' · only drum and keygroup programs are supported',
    '사용할 수 없는 킷 이름': 'This kit name cannot be used', '{} · Note-On Hold 미지원': '{} · Note-On Hold is not supported',
    '{} · 구간 오류 {} {}~{} / {}프레임': '{} · Wrong region: {} {}-{} of {} frames', '구절 확인': 'phrase check', '빈 프로그램': 'Empty program',
    '할당된 WAV가 모두 없음': 'All of its WAV files are missing', '랙이 비어 있거나 샘플 참조 불일치': 'The rack is empty or points to wrong samples',
    '패드 번호 오류 · {}': 'Wrong pad number · {}', '{} · 레조넌스 범위 오류 {}': '{} · Resonance out of range: {}', '{} · ZonePlay 미지원': '{} · This ZonePlay is not supported',
    'MIDI 검증 실패': 'The MIDI notes do not match', '상대 경로 검증 실패': 'The sample paths do not match', '{} · SliceIndex {} 미지원': '{} · SliceIndex {} is not supported',
    '{} · Direction={} 미지원': '{} · Direction={} is not supported', '{} · 벨로시티 범위 오류 {}~{}': '{} · Velocity out of range: {}-{}',
    '{} · 동명 WAV 중복 · {}': '{} · Several WAV files have this name · {}', '{} · First Hit 사용 제외': '{} · First Hit is not supported', '{} · {}={} 미지원': '{} · {}={} is not supported',
    '{} · LFO 종류 {} · Sync {} 미지원': '{} · LFO type {} with Sync {} is not supported', '{} · 샘플 루프 종류 {} 미지원': '{} · Sample loop type {} is not supported',
    '{} · 샘플 루프 구간 또는 역재생 루프 미지원': '{} · This sample loop, or a reversed one, is not supported', '{} · 필터 값 범위 오류 {} · {}': '{} · Filter out of range: {} · {}',
    '{} · 필터 키 트래킹 또는 벨로시티 음수 미지원': '{} · Negative filter key tracking or velocity is not supported', '{} · One-Shot AHDS 엔벌로프 미지원': '{} · A one-shot AHDS envelope is not supported',
    '{} · One-Shot 샘플 끝 디케이 미지원': '{} · A one-shot decay into the sample end is not supported', '{} · 피치 엔벌로프 미지원': '{} · A pitch envelope is not supported',
    '{} · One-Shot 루프 미지원': '{} · A one-shot loop is not supported', '{} · Warp 미지원': '{} · Warp is not supported', '{} · Mute Target 미지원': '{} · Mute Target is not supported',
    '루트 음 범위 밖 {}~{}': 'Root notes out of range: {}-{}', 'Keygroup이 아님': 'Not a keygroup program', '구간마다 설정이 다름 · Sampler {}개 필요': 'Every zone has its own settings · it would take {} Samplers',
    '{} · 필터 Hold 미지원': '{} · Filter Hold is not supported', '{} · ZonePlay {} 미지원': '{} · ZonePlay {} is not supported', '{} · One-Shot Hold 미지원': '{} · One-shot Hold is not supported',
    '구간 또는 샘플 참조 불일치': 'The zones or samples do not match', '{} · WAV 루프 종류 {} 미지원': '{} · WAV loop type {} is not supported',
    '{} · Mute Group 안의 설정이 서로 다름': '{} · The zones of a mute group have different settings', '{} · 같은 건반에 겹친 Mute Group 미지원': '{} · Mute groups on the same keys are not supported',
    '{} · 건반 또는 벨로시티 범위 오류 {}~{} · {}~{}': '{} · Keys or velocities out of range: {}-{} · {}-{}', '{} · Offset이 샘플보다 김': '{} · The offset is longer than the sample',
    '원본과 별도인 저장 폴더를 선택해 줘': 'Please choose an output folder outside the original kits', '변환 중 저장 위치가 변경됨 · {}': 'The output folder changed during the conversion · {}',
    '기존 결과 보호 · {}': 'Kept the existing result · {}', '링크 보호 · {}': 'Will not write through a link · {}', '경로 형식 충돌 · {}': 'A file or folder is in the way · {}',
    '공유 WAV 보호 · {}': 'Kept the shared WAV · {}', '복원 확인 필요 · 원본 백업 {}': 'Please check: the previous files are kept in {}', '경로 보호 · {}': 'Will not overwrite · {}',
    '공유 WAV 변경 감지 · {}': 'A shared WAV has changed · {}', 'WAV 복사 검증 실패 · {}': 'A copied WAV does not match · {}',
    'WAV 형식 또는 오디오 데이터 없음 · {}': 'No audio in this WAV · {}', 'RIFF WAV 헤더 오류 · {}': 'Damaged WAV header · {}', 'WAV 읽기 실패 · {}': 'Cannot read this WAV · {}',
    'WAV 길이 불일치 · {}': 'This WAV is shorter than it says · {}', 'WAV 형식 {} ({}비트) 미지원 · {}': 'WAV format {} ({} bit) is not supported · {}', 'WAV 프레임 정보 오류 · {}': 'Damaged WAV format · {}',
    # log
    '성공': 'Converted', '보류': 'Not supported', '실패': 'Failed', '건너뜀': 'Kept existing', '넘어감': 'Empty', '취소': 'Cancelled', '작업': 'Job', '[취소] {}': '[Cancelled] {}',
    '문제 없음': 'No problems', '샘플이 없는 빈 프로그램이라서 넘어감 · {}개': 'Passed over, empty programs without samples · {}',
    '드럼이나 키그룹이 아니라서 넘어감 · ': 'Passed over, neither drum nor keygroup · ', '{} {}개': '{1} {0}', '저장  {}': 'Output  {}', '결과  ': 'Result  ',
    '로그 저장 · {}': 'Log saved · {}', '로그 파일을 저장하지 못했어.': 'The log file could not be saved.', '{}개 중 {}개까지 하고 멈춤': 'Stopped after {1} of {0}',
    '프리뷰를 들으려면 저장 폴더 안의 팩 폴더들을 Live 브라우저의 Places에 끌어다 놓아 줘. 이미 추가했으면 Live를 다시 열어 줘.':
        "To hear previews, drag the expansion folders in the output folder onto Places in Live's browser. If they are there already, restart Live.",
    '선택한 위치에 XPM 파일이 없어': 'There are no XPM files in what you chose',
    # window
    '익스팬션 폴더 선택': 'Choose expansion folders', '폴더 선택': 'Choose', '익스팬션 폴더를 선택해 줘. ⌘ 또는 Shift로 여러 팩을 고를 수 있어.': 'Choose expansion folders. Hold ⌘ or Shift to pick several.',
    '{}분': '{} min', ' {}분': ' {} min', '{}시간': '{} h', '약 {} 남음': 'about {} left', '남은 시간 계산 중 · {}': 'working out the time left · {}',
    'XPM 파일이나 폴더를 여기에 놓아도 돼': 'You can also drop XPM files or folders here', '기존 결과 확인': 'Already converted', '<b>이 킷의 변환 결과가 이미 있어.</b>': '<b>This kit has been converted before.</b>',
    '입력   {}\n저장   {}': 'Kit   {}\nSaved   {}',
    '덮어쓰면 이 킷의 ADG와 CSV를 교체해. 공유 WAV는 유지해. 건너뛰면 기존 결과를 그대로 유지해.': 'Replace writes the ADG and CSV of this kit again and keeps the shared WAVs. Skip leaves everything as it is.',
    '전체 적용 (이번 작업의 남은 중복 킷)': 'Do this for all other kits of this run', '덮어쓰기': 'Replace', '건너뛰기': 'Skip',
    '☕ 후원하기': '☕ Support', '브라우저에서 Ko-fi 페이지를 열어': 'Opens the Ko-fi page in your browser', '저장 폴더 선택…': 'Choose output folder…', '저장 폴더 선택': 'Choose output folder',
    '한 익스팬션의 킷들은 같은 WAV를 함께 써.': 'Kits of one expansion share their WAV files.',
    '긴 구절을 랙에서 분리 (드럼 제외, 4마디 이상)': 'Split long phrases from the rack (4 bars or more, no drums)', '루프 자동 Warp': 'Warp loops automatically',
    '자동 Warp는 드럼 루프에 Beats, 그 외 루프에 Complex를 적용해. REX는 슬라이스별로 맞춰.\nXPM과 같은 폴더의 WAV를 사용해. MPC 3에서 새로 저장한 XPM은 아직 변환하지 못해.':
        'Automatic Warp uses Beats for drum loops and Complex for other loops; REX loops follow their slices.\nThe WAVs must be next to the XPM. XPMs saved by MPC 3 cannot be converted yet.',
    '대기 중': 'Ready', '실패하거나 MPC와 달라진 부분만 여기에 표시돼.': 'Only failures and differences from the MPC show up here.', '결과 폴더 열기': 'Open results',
    '변환 시작': 'Convert', '변환 취소': 'Cancel', '하던 킷까지만 끝내고 멈춰. 다시 돌릴 때 건너뛰기를 고르면 이어서 할 수 있어.': 'Stops after the kit in progress. To go on later, start again and choose Skip.',
    '건의 · 문의\u3000{}': 'Feedback\u3000{}',
    'GitHub에 글을 남겨 줘. 로그 내용을 같이 적어 주면 좋아. 누구나 볼 수 있는 곳이니 폴더 경로는 지우고 올려 줘.': 'Please open an issue on GitHub and add what the log says. Everyone can read it, so take out your folder paths first.',
    '<b>선택한 익스팬션</b>': '<b>Selected expansions</b>', '<b>선택한 {}</b>': '<b>Selected {}</b>', '익스팬션': 'expansions', '폴더와 XPM': 'folders and XPMs', '0개': '0', '{}개': '{}',
    '변환할 폴더와 XPM 목록': 'Folders and XPMs to convert', '폴더나 XPM을 여기에 놓아 줘.': 'Drop folders or XPMs here.', '선택 항목 빼기': 'Remove selected',
    '⌘ 또는 Shift로 여러 행 선택 · Delete로 목록에서만 빼기': '⌘ or Shift selects several rows · Delete removes them from this list only', '번호': 'No.', '이름': 'Name',
    'XPM 추가…': 'Add XPMs…', '익스팬션 폴더 추가 (여러 개 가능)…': 'Add expansion folders…', '가장 큰 소리 피크': 'Loudest peak', ' 외 {}개': ' and {} more',
    '  →  Drums, Instruments / 원본 하위 폴더 / 이름.adg': '  →  Drums, Instruments / subfolder / name.adg', 'MPC 프로그램 선택': 'Choose MPC programs',
    '저장 위치 (자동 기억)  {}': 'Output (remembered)  {}', '저장 위치 연결 필요  {}': 'Output not connected  {}', '저장 장치를 연결하고 폴더를 다시 선택해 줘.': 'Connect the drive and choose the folder again.',
    '저장 폴더를 선택하면 변환을 시작할 수 있어.': 'Choose an output folder to start.', '변환 준비 완료': 'Ready to convert', 'XPM이나 익스팬션 폴더를 선택해 줘.': 'Choose XPMs or expansion folders.',
    '이번에는 이 위치에 저장하지만 다음 실행을 위해 기억하지 못했어.': 'This folder is used now, but could not be remembered for next time.',
    'XPM 확인 중…': 'Looking for XPMs…', '멈추는 중…': 'Stopping…', '기존 결과 확인 중…': 'Waiting for your choice…', '변환 중…': 'Converting…', '취소함    ': 'Cancelled    ',
    '브라우저를 열지 못했어 · {}': 'The browser could not be opened · {}', '폴더 열기 실패 · {}': 'The folder could not be opened · {}', '변환이 끝나거나 취소하면 창을 닫을 수 있어.': 'You can close the window when the conversion is done or cancelled.',
    '{} · 폴더 접근 요청이 뜨면 확인해 줘': '{} · please allow folder access if macOS asks', '정보': 'About', 'XPM2ADG 정보': 'About XPM2ADG', '라이선스 보기': 'Licenses', '닫기': 'Close',
    '<b>XPM2ADG {}</b><br>MPC의 드럼, 키그룹 프로그램을 Ableton Live용 랙으로 바꿔 주는 무료 앱.<br><br>'
    '개인이 만든 앱이고 Ableton AG, Akai Professional, inMusic과 관련이 없어. Ableton과 Live는 Ableton AG의 상표, Akai Professional과 MPC는 inMusic Brands의 상표야.<br><br>'
    '아무 보증 없이 있는 그대로 제공해. 원본 파일은 바꾸지 않지만 중요한 파일은 미리 백업해 줘. 변환한 킷에는 원본 샘플이 들어가니까 나눠 줘도 되는지는 샘플의 사용권을 확인해 줘.<br><br>'
    '로그 파일에는 폴더 경로와 킷 이름이 들어 있어. 앱이 인터넷으로 보내는 정보는 없어.':
        '<b>XPM2ADG {}</b><br>A free app that turns MPC drum and keygroup programs into racks for Ableton Live.<br><br>'
        'This is an independent project. It is not affiliated with or endorsed by Ableton AG, Akai Professional or inMusic. Ableton and Live are trademarks of Ableton AG. '
        'Akai Professional and MPC are trademarks of inMusic Brands.<br><br>'
        'It comes as is, without any warranty. Your original files are not changed, but please keep a backup of anything important. '
        'Converted kits contain the original samples: check the license of the samples before you share them.<br><br>'
        'Log files contain folder paths and kit names. The app sends nothing over the internet.',
}

language = 'ko'
# The text with the most fixed letters goes first: ' 외 3개' is no '{} {}개'.
PATTERNS = [(re.compile('(.+?)'.join(map(re.escape, key.split('{}'))), re.S), value)
            for key, value in sorted(EN.items(), key=lambda item: -len(item[0].replace('{}', ''))) if '{}' in key]


def tr(text):
    """The text in the chosen language."""
    if language == 'ko' or not re.search('[가-힣]', text):
        return text
    if text in EN:
        return EN[text]
    for pattern, value in PATTERNS:
        found = pattern.fullmatch(text)
        if found:
            return value.format(*found.groups())
    return text


def use(name):
    global language
    language = 'ko' if name == 'ko' else 'en'
