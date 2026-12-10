"""The keys the Android app's releases are signed with: make one, see which there are, choose the one the
compiler offers, and set the one password they all open with.

    py tools\\android_keys.py

It lists the keys in C:\\Android\\Keys and says which is the default - the one ANDROID_KEYSTORE names, which
the compiler offers when it asks where the key is, here and in every project that signs with these keys - then
offers:

1. Make a new key.  It asks for a name (Enter alone for "release") and makes C:\\Android\\Keys\\<name>.p12
   with the JDK's keytool, with the store type and alias android/app/build.gradle signs with when nothing
   else is given (read from it), and the password ANDROID_KEYS_PASSWORD (3, below).  It never overwrites a
   file.  With no default key, the new one becomes it; otherwise the default stays as it was.
2. Choose the default key: one of those, or a key file somewhere else, such as one you were given.
3. Set the password, the one every key there opens with, for every project that signs with them: set once
   for this user, and written nowhere in the repository.  Once it is set, the same choice changes it.
   Either way every key in the folder, and the default key wherever it is, is given it, so that they all
   go on opening with it: a key that opens with the password it had is changed straight away, and for any
   other it asks that key's own password, or leaves it as it is.  A key keeps being the same key with a new
   password, so phones go on taking its updates.  Each key is changed on a copy first, and put in place
   only once the copy opens with the new password.

ANDROID_KEYSTORE and the password are set with setx, for this user alone, and every project that signs with
these keys reads the same two; on the Mac it says the line to add to ~/.zprofile.  The password is never
shown, nor put on a command line but setx's.
"""
from __future__ import annotations

import getpass
import glob
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import android_setup as setup                           # noqa: E402  saved, remember; and compiler with it

compiler = setup.compiler
host = setup.host
say = compiler.say
DEFAULT_NAME = 'release'
#: the one password every key in C:\Android\Keys opens with, for every project that signs with them
PASSWORD = compiler.KEYS_PASSWORD
#: the variables keytool reads a changed key's passwords from, never its command line
NEW, OLD = 'AD_NEW_PASSWORD', 'AD_OLD_PASSWORD'


def keys() -> list:
    return sorted(glob.glob(os.path.join(compiler.KEYS, '*.p12')), key=str.lower)


def find_keytool() -> str:
    java = compiler.find_java()
    keytool = os.path.join(os.path.dirname(java), 'keytool' + setup.EXE) if java else ''
    return keytool if os.path.isfile(keytool) else ''


def signing() -> dict:
    """What android/app/build.gradle opens a key with when no AD_KEY_... variable says otherwise: its store
    type and the default of AD_KEY_ALIAS.  Read from it, so a key made here is always one the build can
    open; the password is ANDROID_KEYS_PASSWORD, which the build reads too."""
    with open(os.path.join(compiler.ANDROID, 'app', 'build.gradle'), encoding='utf-8') as fh:
        text = fh.read()
    found = dict(re.findall(r"getenv\('(AD_KEY_ALIAS)'\)\s*\?:\s*'([^']*)'", text))
    store = re.search(r"\bstoreType\s+'([^']*)'", text)
    if store:
        found['storeType'] = store.group(1)
    return found if len(found) == 2 else {}


def opens(keytool: str, path: str, variable: str, env: dict) -> bool:
    """Whether the key at path opens with the password in env[variable]."""
    return subprocess.run([keytool, '-list', '-keystore', path, '-storepass:env', variable], env=env,
                          capture_output=True, text=True, stdin=subprocess.DEVNULL).returncode == 0


def advice(path: str) -> None:
    say('The key is %s. Back it up somewhere safe and private, never in the repository, and hand it on with '
        'the project.' % path)
    say('Every release has to be signed with this same key, or phones will not install it over the one they '
        'have.')


def ask_password() -> str:
    """The new password, typed twice and never shown; '' when Enter alone was pressed, the two differ or it
    cannot be used."""
    say('Nothing is shown as you type.')
    try:
        first = getpass.getpass('The new password, then Enter: ')
        if not first:
            say('Nothing was changed.')
            return ''
        again = getpass.getpass('The new password again, to be sure, then Enter: ')
    except (EOFError, KeyboardInterrupt):
        say()
        say('Nothing was changed.')
        return ''
    if first != again:
        say('The two were not the same. Nothing was changed.')
        return ''
    if len(first) < 6:
        say("A password needs at least six characters, keytool's rule. Nothing was changed.")
        return ''
    if first != first.strip() or '%' in first:
        say('A password cannot start or end with a space, nor have % in it, which Windows reads as the name of '
            'another setting. Nothing was changed.')
        return ''
    return first


def save_password(value: str) -> None:
    """Keep the password for this user for good, and for the rest of this run, never saying it."""
    os.environ[PASSWORD] = value
    if not host.WINDOWS:
        say('Add this line to the file .zprofile in your home folder, with the password between the quotes '
            '(in place of the line there already, if there is one), then open a new Terminal:')
        say('  export %s="..."' % PASSWORD)
        return
    try:
        done = subprocess.run(['setx', PASSWORD, value], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL).returncode == 0
    except OSError:
        done = False
    if done:
        say('The password is saved as %s, for your Windows user. A command prompt opened from now on sees it, '
            'and the compiler reads it even in an older one.' % PASSWORD)
    else:
        say('Windows would not save it. Save it yourself: open "Edit environment variables for your account" '
            'from the Start menu, and give your user the variable %s, with the password as its value.'
            % PASSWORD)


def give_password(keytool: str, path: str, old: str, env: dict) -> bool:
    """Change the key at path to the password in env[NEW], from the one in env[old].  It is changed on a copy
    beside it, and the copy put in its place only once it opens with the new password, so that a failure
    leaves the key as it was."""
    work = path + '.new'
    try:
        shutil.copyfile(path, work)
        changed = subprocess.run([keytool, '-storepasswd', '-keystore', work, '-storepass:env', old,
                                  '-new:env', NEW], env=env, capture_output=True, text=True,
                                 stdin=subprocess.DEVNULL).returncode == 0
        if not changed or not opens(keytool, work, NEW, env):
            return False
        os.replace(work, path)
        return True
    except OSError:
        return False
    finally:
        if os.path.exists(work):
            os.remove(work)


def set_password() -> int:
    """Choice 3: set the password every key opens with, or change it, and give it to every key in the
    folder, and to the default key wherever it is."""
    keytool = find_keytool()
    if not keytool:
        say('There is no keytool: it comes with Java, step 2 of %s.' % setup.README)
        return 1
    present = setup.saved(PASSWORD)
    if present:
        say('A password is set already, and the keys open with it. To change it, type the new password you '
            'want every key to open with from now on, not the one set now: the keys that open with the one set '
            'now are changed to it. To keep the password as it is, press Enter.')
    else:
        say('No password is set yet. Type the password you want every key in %s to open with from now on. A '
            'key there that opens with another password is asked about next: type that key\'s own password, '
            'and it is given the new one. To stop, press Enter.' % compiler.KEYS)
    new = ask_password()
    if not new:
        return 1
    same = new == present
    env = dict(os.environ, **{NEW: new, OLD: present})
    given, left = [], []
    targets = keys()
    default, _why = compiler.remembered_key()
    if default and os.path.normcase(os.path.abspath(default)) not in map(os.path.normcase, targets):
        targets.append(os.path.abspath(default))        # the default key follows the password, wherever it is
    for path in targets:
        inside = os.path.normcase(os.path.dirname(path)) == os.path.normcase(compiler.KEYS)
        name = os.path.basename(path) if inside else path
        if opens(keytool, path, NEW, env):
            continue
        old = OLD
        if not (present and opens(keytool, path, OLD, env)):
            old = 'AD_OWN_PASSWORD'
            while True:
                try:
                    env[old] = getpass.getpass('%s does not open with %s. Type its own password to give it the '
                                               'new one, or press Enter to leave it as it is: '
                                               % (name, 'the password set before' if present and not same
                                                  else 'that password'))
                except (EOFError, KeyboardInterrupt):
                    env[old] = ''
                if not env[old] or opens(keytool, path, old, env):
                    break
                say('That is not its password either.')
            if not env[old]:
                left.append(name)
                continue
        if give_password(keytool, path, old, env):
            given.append(name)
        else:
            left.append(name)
            say('%s could not be changed, and is as it was.' % name)
    if given:
        say('Given the new password: %s.' % ', '.join(given))
    if left:
        say('Left as they were, and so not used by the build until they are given it: %s. Choose 3 again, '
            'with the same password, to give it to them.' % ', '.join(left))
    if same:
        say('That is the password already, so it stays as it is.')
    else:
        save_password(new)
    return 0


def make() -> int:
    try:
        name = input('Name for the new key, then Enter. Enter alone names it %s: ' % DEFAULT_NAME).strip()
    except EOFError:
        name = ''
    name = re.sub(r'\.p12$', '', name, flags=re.IGNORECASE).strip() or DEFAULT_NAME
    if re.search(r'[\\/:*?"<>|]', name):
        say('A name cannot have any of these in it: \\ / : * ? " < > |. Run this again with another.')
        return 1
    path = os.path.join(compiler.KEYS, name + '.p12')
    if os.path.exists(path):
        say('There is already a key called %s, and a key is never overwritten. Run this again and give '
            'another name.' % name)
        return 1
    keytool = find_keytool()
    if not keytool:
        say('There is no keytool: it comes with Java, step 2 of %s.' % setup.README)
        return 1
    sign = signing()
    if not sign:
        say('android/app/build.gradle no longer says the store type and alias it signs with, in the form this '
            'reads, so no key was made.')
        return 1
    if not setup.saved(PASSWORD):
        say('First the password every key opens with, which is not set yet.')
        if set_password() or not setup.saved(PASSWORD):
            say('No key was made.')
            return 1
    before, _why = compiler.remembered_key()            # the default before this key, kept as it is (below)
    os.makedirs(compiler.KEYS, exist_ok=True)
    say('Making the key %s, with the password %s.' % (path, PASSWORD))
    try:
        # the password goes to keytool in the variable, never on its command line
        status = subprocess.run(
            [keytool, '-genkeypair', '-keystore', path, '-storetype', sign['storeType'],
             '-alias', sign['AD_KEY_ALIAS'], '-keyalg', 'RSA', '-keysize', '2048', '-validity', '10000',
             '-storepass:env', PASSWORD, '-keypass:env', PASSWORD, '-dname', 'CN=Audio Defence'],
            env=dict(os.environ), stdin=subprocess.DEVNULL).returncode
    except OSError as error:
        say('keytool would not start: %s' % error)
        return 1
    if status or not os.path.isfile(path):
        say('keytool failed; what it said is above.')
        return 1
    say('Made.')
    if before:
        # the default stays, for every project that signs with these keys: named in ANDROID_KEYSTORE now if it
        # was only the folder's one key, so that the new key beside it changes nothing (a release signed with
        # another key would not install over the one players have)
        if not setup.saved('ANDROID_KEYSTORE'):
            setup.remember('ANDROID_KEYSTORE', before)
        say('The default is still %s. To use the new key instead, run this again and choose it.' % before)
    else:
        setup.remember('ANDROID_KEYSTORE', path)
        say('It is the default key now.')
    advice(path)
    return 0


def choose(found: list) -> int:
    if found:
        say('The keys in %s:' % compiler.KEYS)
        for number, path in enumerate(found, 1):
            say('  %d. %s' % (number, os.path.basename(path)))
    else:
        say('There are no keys in %s.' % compiler.KEYS)
    try:
        typed = input(('Type 1 for %s' % os.path.basename(found[0]) if len(found) == 1 else
                       'Type the number of the key, 1 to %d' % len(found)) +
                      ', or the path to a key file somewhere else, then Enter: ' if found else
                      'Type the path to a key file, then Enter: ')
    except EOFError:
        typed = ''
    typed = typed.strip().strip('"')
    if typed.isdigit() and 1 <= int(typed) <= len(found):
        path = found[int(typed) - 1]
    elif typed and os.path.isfile(typed):
        path = os.path.abspath(typed)
    else:
        say('There is no key %s. Nothing was changed.' % (typed or 'chosen'))
        return 1
    setup.remember('ANDROID_KEYSTORE', path)
    say('The default key is %s.' % path)
    if os.path.normcase(os.path.dirname(path)) != os.path.normcase(compiler.KEYS):
        say('If it was made with another alias or another password than the ones this tool uses, set them in '
            'AD_KEY_ALIAS, AD_KEYSTORE_PASSWORD and AD_KEY_PASSWORD too: see A release, in the README.')
    advice(path)
    return 0


def main() -> int:
    default = setup.saved('ANDROID_KEYSTORE')
    found = keys()
    say('Signing keys, in %s.' % compiler.KEYS)
    if not found:
        say('There are none yet.')
    only = not default and len(found) == 1             # the only key there is the default without being named
    for number, path in enumerate(found, 1):
        same = only or (default and os.path.normcase(path) == os.path.normcase(os.path.abspath(default)))
        say('  %d. %s%s' % (number, os.path.basename(path), ', the default' if same else ''))
    if default and not any(os.path.normcase(p) == os.path.normcase(os.path.abspath(default)) for p in found):
        say('The default, ANDROID_KEYSTORE, is %s%s.' % (default, '' if os.path.isfile(default) else
                                                    ', which is not there'))
    elif only:
        say('It is the default, being the only key here. ANDROID_KEYSTORE does not name it yet: choose it with '
            '2 to name it, so that it stays the default whatever else is put in the folder.')
    elif not default and found:
        say('None is the default: ANDROID_KEYSTORE is not set. Choose one with 2.')
    present = setup.saved(PASSWORD)
    say('The password they open with, %s, is %s.' % (PASSWORD, 'set' if present else 'not set yet: choose 3'))
    say()
    say('  1. Make a new key')
    say('  2. Choose the default key')
    say('  3. %s' % ('Change the password, for every key here' if present else
                     'Set the password every key opens with'))
    say('  0. Quit')
    try:
        choice = input('Type a number and press Enter: ').strip()
    except EOFError:
        choice = '0'
    if choice == '1':
        return make()
    if choice == '2':
        return choose(found)
    if choice == '3':
        return set_password()
    return 0


if __name__ == '__main__':
    status = main()
    if sys.stdin.isatty():                              # double-clicked: wait, so the end can be heard
        try:
            input('Finished. Press Enter to close this window.')
        except EOFError:
            pass
    sys.exit(status)
