const form = document.getElementById('login-form');
const errorBox = document.getElementById('login-error');
const button = document.querySelector('[data-testid="login-btn"]');

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  errorBox.hidden = true;
  const username = document.querySelector('[data-testid="username"]').value.trim();
  const password = document.querySelector('[data-testid="password"]').value;
  if (!username || !password) {
    errorBox.textContent = '请输入账号和密码';
    errorBox.hidden = false;
    return;
  }
  button.disabled = true;
  button.querySelector('span').textContent = '正在登录…';
  try {
    const response = await fetch('/api/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    });
    const data = await response.json();
    if (!response.ok || !data.ok) {
      throw new Error(data.error || '登录失败');
    }
    window.location.href = data.redirect || '/dashboard';
  } catch (error) {
    errorBox.textContent = error.message;
    errorBox.hidden = false;
    button.disabled = false;
    button.querySelector('span').textContent = '进入任务台';
  }
});
