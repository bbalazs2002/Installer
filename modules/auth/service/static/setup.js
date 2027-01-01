// The account setup: the password first, the authenticator (QR code and code) second. "Continue"
// asks the server whether the password is acceptable (it changes nothing) before the QR code is
// shown, and "Save" asks again with the code before the form is sent, so a wrong entry never
// costs a profile in the authenticator app. Without this script both parts are on the page and
// the form is sent in one go.
(function () {
  var form = document.getElementById('setup-form');
  if (!form || form.dataset.step !== 'two') return;
  var one = document.getElementById('setup-step-password');
  var two = document.getElementById('setup-step-authenticator');
  var next = document.getElementById('setup-next');
  var back = document.getElementById('setup-back');
  var passwordError = document.getElementById('setup-check-error');
  var codeError = document.getElementById('setup-code-error');
  document.documentElement.classList.add('js');

  function show(card) {
    one.hidden = card !== 1;
    two.hidden = card !== 2;
    var target = card === 1 ? form.elements.password : form.elements.code;
    if (target) target.focus();
  }

  function message(box, text) {
    box.textContent = text || '';
    box.hidden = !text;
  }

  function check(step) {
    var body = { step: step };
    ['password', 'password2', 'secret', 'tag', 'code'].forEach(function (name) {
      if (form.elements[name]) body[name] = form.elements[name].value;
    });
    return fetch(form.dataset.check, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': form.elements._csrf.value },
      credentials: 'same-origin',
      body: JSON.stringify(body),
    }).then(function (response) { return response.json(); });
  }

  function guarded(button, work) {
    button.disabled = true;
    work().catch(function () {
      message(one.hidden ? codeError : passwordError, form.dataset.msgConnection);
    }).then(function () { button.disabled = false; });
  }

  function forward() {
    message(passwordError, '');
    if (!form.elements.password.value || !form.elements.password2.value) {
      form.elements.password.reportValidity();
      return;
    }
    guarded(next, function () {
      return check('password').then(function (result) {
        if (result.ok) show(2);
        else message(passwordError, result.error);
      });
    });
  }

  next.addEventListener('click', forward);
  back.addEventListener('click', function () { show(1); });
  one.addEventListener('keydown', function (event) {
    if (event.key === 'Enter') { event.preventDefault(); forward(); }
  });
  form.addEventListener('submit', function (event) {
    event.preventDefault();
    message(codeError, '');
    var submit = form.querySelector('button[type=submit]');
    guarded(submit, function () {
      return check('all').then(function (result) {
        if (result.ok) {
          form.submit();
        } else if (result.field === 'bad_password') {
          show(1);
          message(passwordError, result.error);
        } else {
          message(codeError, result.error);
        }
      });
    });
  });
  show(1);
})();
