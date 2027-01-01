// The two-step login: "Tovább" asks the server whether the e-mail and the password are right
// (it creates nothing) and only then shows the second card. Without this script both cards are
// visible and the form is sent in one go.
(function () {
  var form = document.getElementById('login-form');
  if (!form) return;
  var one = document.getElementById('card-1');
  var two = document.getElementById('card-2');
  var next = document.getElementById('next-button');
  var back = document.getElementById('back-button');
  var error = document.getElementById('check-error');
  document.documentElement.classList.add('js');

  function show(card) {
    one.hidden = card !== 1;
    two.hidden = card !== 2;
    var target = card === 1 ? form.elements.email : form.elements.code;
    if (target) target.focus();
  }

  function fail(text) {
    error.textContent = text;
    error.hidden = false;
  }

  function check() {
    error.hidden = true;
    if (!form.elements.email.value || !form.elements.password.value) {
      fail('Add meg az e-mail címet és a jelszót.');
      return;
    }
    next.disabled = true;
    fetch(form.dataset.check, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': form.elements._csrf.value },
      credentials: 'same-origin',
      body: JSON.stringify({ email: form.elements.email.value, password: form.elements.password.value }),
    })
      .then(function (response) { return response.json(); })
      .then(function (result) {
        if (result.ok) show(2);
        else fail(result.error || 'Hibás e-mail cím vagy jelszó.');
      })
      .catch(function () { fail('A kapcsolat megszakadt, próbáld újra.'); })
      .then(function () { next.disabled = false; });
  }

  next.addEventListener('click', check);
  back.addEventListener('click', function () { show(1); });
  one.addEventListener('keydown', function (event) {
    if (event.key === 'Enter') { event.preventDefault(); check(); }
  });
  show(1);
})();
