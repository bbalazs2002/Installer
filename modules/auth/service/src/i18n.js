// The languages of the pages. The source text is English (it is the default); ``HU`` holds the
// Hungarian text, keyed by the English one. A text with ``{name}`` gets its values from ``vars``.
// Values are not escaped here: the pages escape what they print.

export const LANGS = ['en', 'hu'];
export const DEFAULT_LANG = 'en';

const HU = {
  // general
  Error: 'Hiba',
  'Page not found.': 'Nincs ilyen oldal.',
  'Internal error.': 'Belső hiba.',
  'Sign-in by {domain}': 'Bejelentkezés: {domain}',
  'Continue': 'Tovább',
  Back: 'Vissza',
  Cancel: 'Mégse',
  Save: 'Mentés',
  Change: 'Módosítás',
  // invitations, refusals
  'You are invited to {app}': 'Meghívást kaptál ide: {app}',
  'Create your account ({email}).': 'Hozd létre a fiókodat ({email}).',
  'Your name': 'A neved',
  'Back to {app}': 'Vissza ide: {app}',
  'You are signed in as {name} ({email}).': 'Be vagy jelentkezve mint {name} ({email}).',
  'Use another account': 'Másik fiók használata',
  'This invitation is for another account': 'Ez a meghívó másik fiókhoz tartozik',
  'The invitation to {app} was made for another e-mail address.': 'A(z) {app} meghívója másik e-mail címre szól.',
  'You are signed in as {name} ({email}). Accepting lets you use {app}.': 'Be vagy jelentkezve mint {name} ({email}). Az elfogadással használhatod ezt: {app}.',
  'Accept the invitation': 'Meghívó elfogadása',
  'Invitation accepted': 'Meghívó elfogadva',
  'The invitation has expired or was already used. Ask the maintainer for a new one.': 'A meghívó lejárt, vagy már felhasználták. Kérj újat a karbantartótól.',
  'The invitation was already used.': 'A meghívót már felhasználták.',
  'The application is not available.': 'Az alkalmazás nem érhető el.',
  // login
  'Sign in': 'Belépés',
  'Sign in to use {app}.': 'A(z) {app} használatához jelentkezz be.',
  'E-mail address': 'E-mail cím',
  Password: 'Jelszó',
  'Code of the authenticator app': 'Hitelesítő alkalmazás kódja',
  'I do not have my phone': 'Nincs nálam a telefon',
  'One-time recovery code': 'Egyszer használható tartalékkód',
  'Enter the e-mail address and the password.': 'Add meg az e-mail címet és a jelszót.',
  'Wrong e-mail address or password.': 'Hibás e-mail cím vagy jelszó.',
  'Too many failed attempts. Try again later.': 'Túl sok sikertelen próbálkozás. Próbáld később.',
  'The sign-in failed. Check your details and the code.':
    'A belépés nem sikerült. Ellenőrizd az adataidat és a kódot.',
  'The connection was lost, try again.': 'A kapcsolat megszakadt, próbáld újra.',
  'You have signed out': 'Kiléptél',
  // setup
  'Set up your account': 'Fiók beállítása',
  'Welcome, {name}!': 'Üdv, {name}!',
  'Set up how you sign in ({email}).': 'Állítsd be a belépésedet ({email}).',
  'Choose a password': 'Válassz jelszót',
  'New password (at least {n} characters)': 'Új jelszó (legalább {n} karakter)',
  'Repeat the password': 'Jelszó újra',
  'Authenticator app': 'Hitelesítő alkalmazás',
  'Scan the code with the authenticator app, or enter this key by hand:':
    'Olvasd be a kódot a hitelesítő alkalmazással, vagy add meg kézzel ezt a kulcsot:',
  'The code from the app': 'A kód az alkalmazásból',
  'The link has expired or was already used. Ask the maintainer for a new one.':
    'A link lejárt vagy már felhasználták. Kérj újat a karbantartótól.',
  'Invalid link': 'Érvénytelen link',
  'Save the recovery codes': 'Mentsd el a tartalékkódokat',
  'If you lose your phone, these let you sign in. Each works once, and you will not see them again.':
    'Ha elveszíted a telefonodat, ezekkel léphetsz be. Mindegyik csak egyszer használható, és ezután nem látod őket újra.',
  'Recovery codes': 'Tartalékkódok',
  'Your account ({email}) is ready.': 'A fiókod ({email}) kész.',
  // authorize
  'Connect the application': 'Alkalmazás összekapcsolása',
  'The application gets your name ({name}) and your e-mail address ({email}) to sign you in. It never sees your password or your codes.':
    'Az alkalmazás a belépéshez megkapja a nevedet ({name}) és az e-mail címedet ({email}). A jelszavadat és a kódjaidat soha nem látja.',
  'Connect and sign in': 'Összekapcsolás és belépés',
  'No access': 'Nincs hozzáférés',
  'You have no access to this application: {app}.': 'Nincs hozzáférésed ehhez az alkalmazáshoz: {app}.',
  'You have no access to this application.': 'Nincs hozzáférésed ehhez az alkalmazáshoz.',
  'Unknown application.': 'Ismeretlen alkalmazás.',
  'The redirect address is not registered for this application.':
    'A visszairányítási cím nincs regisztrálva ennél az alkalmazásnál.',
  'The state value is missing or too long.': 'Hiányzó vagy túl hosszú állapotjelző.',
  'Only the S256 method is allowed.': 'Csak az S256 módszer engedélyezett.',
  'The code_challenge is not valid.': 'A code_challenge érvénytelen.',
  // profile
  Account: 'Fiók',
  administrator: 'adminisztrátor',
  'Connected applications': 'Összekapcsolt alkalmazások',
  Application: 'Alkalmazás',
  'Last used': 'Utoljára',
  Disconnect: 'Szétkapcsolás',
  'No application is connected yet.': 'Még nincs összekapcsolt alkalmazás.',
  'Signed-in devices': 'Bejelentkezett eszközök',
  Device: 'Eszköz',
  'Last activity': 'Utolsó aktivitás',
  Applications: 'Alkalmazások',
  '(this device)': '(ez az eszköz)',
  'Unknown browser': 'Ismeretlen böngésző',
  'Sign out of the other devices': 'Kilépés a többi eszközről',
  'Sign out everywhere': 'Kilépés mindenhonnan',
  'Sign out': 'Kilépés',
  Name: 'Név',
  'New e-mail address': 'Új e-mail cím',
  'Current password': 'Jelenlegi jelszó',
  'Code from the authenticator app': 'Kód a hitelesítő alkalmazásból',
  'New password': 'Új jelszó',
  'Authenticator app and recovery codes': 'Hitelesítő alkalmazás és tartalékkódok',
  'Recovery codes left: {n}.': 'Megmaradt tartalékkódok: {n}.',
  'Delete the account': 'Fiók törlése',
  'This removes your account, your devices and every connection to an application. It cannot be undone.': 'Ez törli a fiókodat, az eszközeidet és az alkalmazásokkal való összes kapcsolatot. Nem vonható vissza.',
  'Type your e-mail address to confirm': 'A megerősítéshez írd be az e-mail címed',
  'Delete my account': 'Fiókom törlése',
  'Your account was deleted': 'A fiókod törölve lett',
  'Your account and its connections are gone.': 'A fiókod és a kapcsolatai megszűntek.',
  'The e-mail address does not match.': 'Az e-mail cím nem egyezik.',
  'This is the last administrator; make another one first.': 'Ez az utolsó adminisztrátor; előbb legyen másik.',
  'Change phone': 'Telefon cseréje',
  'Repeat the new password': 'Az új jelszó újra',
  'Get new recovery codes': 'Új tartalékkódok kérése',
  'Recent events': 'Legutóbbi események',
  'The name was saved.': 'A név mentve.',
  'The e-mail address was changed.': 'Az e-mail cím módosítva.',
  'The password was changed.': 'A jelszó módosítva.',
  'The application was disconnected.': 'Az alkalmazás szétkapcsolva.',
  'You were signed out of the other devices.': 'Kiléptél a többi eszközről.',
  'The new authenticator app is set up.': 'Az új hitelesítő alkalmazás beállítva.',
  'The current password or code does not match.': 'A jelenlegi jelszó vagy kód nem egyezik.',
  'New authenticator app': 'Új hitelesítő alkalmazás',
  'The code of the new app': 'Az új alkalmazás kódja',
  'Current code or recovery code': 'Jelenlegi kód vagy tartalékkód',
  Replace: 'Csere',
  'New recovery codes': 'Új tartalékkódok',
  'The old ones are void. Save these; you will not see them again.':
    'A régiek érvénytelenek. Mentsd el ezeket; többé nem látod őket.',
  'Back to the account': 'Vissza a fiókhoz',
  // events
  'Signed in': 'Belépés',
  'Signed in to an application': 'Belépés alkalmazásba',
  'Application connected': 'Alkalmazás összekapcsolva',
  'Application disconnected': 'Alkalmazás szétkapcsolva',
  'Password changed': 'Jelszó módosítva',
  'E-mail address changed': 'E-mail cím módosítva',
  'Authenticator app replaced': 'Hitelesítő alkalmazás cserélve',
  'New recovery codes issued': 'Új tartalékkódok',
  'Account set up': 'Fiók beállítva',
  'Account set up again': 'Fiók újra beállítva',
  'Signed out': 'Kilépés',
  'Signed out of the other devices': 'Kilépés a többi eszközről',
  'Signed out everywhere': 'Kilépés mindenhonnan',
  // errors of the service
  'The e-mail address is not valid.': 'Az e-mail cím nem érvényes.',
  'The password must be at least 12 characters long.': 'A jelszó legalább 12 karakter legyen.',
  'The password must not be the e-mail address.': 'A jelszó nem egyezhet az e-mail címmel.',
  'The name is required.': 'A név megadása kötelező.',
  'There is already an account with this e-mail address.': 'Ilyen e-mail címmel már van felhasználó.',
  'The link has expired or was already used.': 'A link lejárt vagy már felhasználták.',
  'The link was already used.': 'A link már felhasználták.',
  'The two passwords do not match.': 'A két jelszó nem egyezik.',
  'This page has expired, please reload it.': 'Az oldal lejárt, töltsd be újra.',
  'The code does not match. Check the clock of your phone and try again.':
    'A kód nem egyezik. Ellenőrizd a telefon óráját, és próbáld újra.',
  'The code does not match.': 'A kód nem egyezik.',
  'Invalid request (origin).': 'Érvénytelen kérés (origin).',
  'The request is too large.': 'A kérés túl nagy.',
  'The service is busy, try again.': 'A szolgáltatás most túlterhelt, próbáld újra.',
};

/** ``t(text, vars)`` for a language; an unknown language is English. */
export function translator(lang) {
  const table = lang === 'hu' ? HU : null;
  return (text, vars) => {
    const base = table?.[text] ?? text;
    return vars ? base.replace(/\{(\w+)\}/g, (m, key) => (key in vars ? String(vars[key]) : m)) : base;
  };
}

export const hungarian = HU;

export function languageOf(cookies) {
  return LANGS.includes(cookies?.lang) ? cookies.lang : DEFAULT_LANG;
}
