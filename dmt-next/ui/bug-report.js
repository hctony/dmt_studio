(() => {
 const submit = $('bug-report'), status = $('bug-report-status');
 if (!window.studio.submitBugReport) return;
 let reportState = '';
 const messages = {
  BUG_REPORT_NOT_CONFIGURED: ['A PC에서 버그 제출 설정을 먼저 저장하세요.', '請先在 A 電腦儲存問題回報設定。'],
  BUG_REPORT_INVALID_REPO: ['GitHub 저장소를 소유자/저장소 형식으로 입력하세요.', '請使用「擁有者/儲存庫」格式輸入 GitHub 儲存庫。'],
  BUG_REPORT_PRIVATE_REPO_REQUIRED: ['비공개 GitHub 저장소를 선택하세요.', '請選擇 GitHub 私人儲存庫。'],
  BUG_REPORT_TOKEN_INVALID: ['버그 제출용 GitHub 세분화 토큰을 입력하세요.', '請輸入問題回報專用的 GitHub 細緻權杖。'],
  BUG_REPORT_GITHUB_PERMISSION: ['GitHub 토큰의 만료일과 저장소 Contents 권한을 확인하세요.', '請確認 GitHub 權杖的有效期限和儲存庫 Contents 權限。'],
  BUG_REPORT_GITHUB_UNREACHABLE: ['A PC의 GitHub 연결을 확인한 뒤 다시 시도하세요.', '請確認 A 電腦可連線至 GitHub 後重試。'],
  BUG_REPORT_STORAGE_UNAVAILABLE: ['Windows 로그인 계정의 암호화 저장소를 사용할 수 없습니다.', '目前的 Windows 登入帳戶無法使用加密儲存。'],
  BUG_REPORT_BUSY: ['진행 중인 제출이 끝나면 다시 시도하세요.', '請等待目前的回報完成後重試。'],
  BUG_REPORT_CONNECT_REQUIRED: ['먼저 A PC에 연결하세요.', '請先連接 A 電腦。'],
  BUG_REPORT_EMPTY_IMAGE: ['앱 창을 연 상태에서 다시 제출하세요.', '請保持應用程式視窗開啟後重新回報。'],
  BUG_REPORT_INVALID_IMAGE: ['화면 이미지를 읽을 수 없습니다. 창을 다시 열고 시도하세요.', '無法讀取畫面影像。請重新開啟視窗後重試。'],
 };
 function describe(error) {
  const code = String(error?.message).match(/BUG_REPORT_[A-Z_]+/)?.[0];
  return tr(...(messages[code] || ['버그 제출을 완료하지 못했습니다. 다시 시도하세요.', '無法完成問題回報，請重試。']));
 }
 const settings = window.studio.bugReportSettings ? el('button') : null;
 function labels() {
  submit.textContent = submit.disabled ? tr('전송 중…', '正在傳送…') : tr('버그 제출', '回報問題');
  submit.title = tr('현재 DMT Studio 화면을 이미지로 제출합니다.', '回報目前的 DMT Studio 畫面影像。');
  if (settings) settings.textContent = tr('버그 제출 설정', '問題回報設定');
  status.hidden = !reportState;
  status.textContent = typeof reportState === 'string'
   ? (reportState ? tr('제출 완료', '已回報') + ' · ' + reportState : '')
   : describe(reportState);
 }
 submit.hidden = false;
 labels();
 $('language').addEventListener('change', labels);
 submit.onclick = async () => {
  submit.disabled = true;
  reportState = '';
  labels();
  try {reportState = (await window.studio.submitBugReport()).id;}
  catch (error) {reportState = error;}
  finally {submit.disabled = false; labels();}
 };
 if (!settings) return;
 document.querySelector('footer').append(settings);
 settings.onclick = async () => {
  try {
   const current = await window.studio.bugReportSettings();
   const form = el('form', 'column bug-report-settings');
   const repoLabel = el('label', 'column', tr('비공개 GitHub 저장소', 'GitHub 私人儲存庫'));
   const repo = el('input');
   repo.type = 'text'; repo.required = true; repo.value = current.repo;
   repoLabel.append(repo);
   const tokenLabel = el('label', 'column', tr('GitHub 세분화 토큰', 'GitHub 細緻權杖'));
   const token = el('input');
   token.type = 'password'; token.autocomplete = 'off'; token.required = !current.configured;
   if (current.configured) token.placeholder = tr('비워 두면 기존 토큰 사용', '留空以使用目前的權杖');
   tokenLabel.append(token);
   const help = el('p', '', tr(
    '이 저장소에 Contents 읽기·쓰기 권한을 부여한 토큰을 사용하세요. 토큰은 A PC에 암호화해 저장합니다.',
    '請使用已授予此儲存庫 Contents 讀寫權限的權杖。權杖將加密儲存於 A 電腦。'));
   const detail = el('p');
   detail.setAttribute('role', 'status');
   const actions = el('div', 'modal-actions');
   const open = el('button', '', tr('GitHub 저장소 열기', '開啟 GitHub 儲存庫'));
   open.type = 'button';
   open.onclick = () => window.studio.openBugReports().catch(error => {detail.textContent = describe(error);});
   const save = el('button', '', tr('저장', '儲存'));
   save.type = 'submit';
   actions.append(open, save);
   form.append(repoLabel, tokenLabel, help, detail, actions);
   const overlay = modal(settings.textContent, form, () => overlay.remove());
   document.body.append(overlay);
   form.onsubmit = async event => {
    event.preventDefault();
    save.disabled = true;
    try {
     await window.studio.saveBugReportSettings({repo: repo.value, token: token.value});
     overlay.remove();
    } catch (error) {detail.textContent = describe(error);}
    finally {token.value = ''; save.disabled = false;}
   };
  } catch (error) {reportState = error; labels();}
 };
})();
