"""Small DevTools pipe client: real frames and keyboard events without a driver package."""
import base64
import json
import os
import select
import subprocess
import sys
import time


def run_page(chrome, path, tmp_path, viewport):
    width, height = map(int, viewport.split(','))
    command_read, command_write = os.pipe()
    response_read, response_write = os.pipe()

    log = (tmp_path/'chrome.log').open('w')
    # Install Chrome's expected pipe descriptors after Popen closes unrelated FDs.
    launcher = ('import os,sys; os.dup2(int(sys.argv[1]),3); '
                'os.dup2(int(sys.argv[2]),4); os.execv(sys.argv[3],sys.argv[3:])')
    process = subprocess.Popen([
        sys.executable, '-c', launcher, str(command_read), str(response_write),
        chrome, '--headless', '--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu',
        '--disable-background-networking', '--no-proxy-server', '--remote-debugging-pipe',
        f'--user-data-dir={tmp_path/"chrome"}', f'--window-size={viewport}', 'about:blank',
    ], pass_fds=(command_read, response_write),
        stdout=log, stderr=log)
    os.close(command_read)
    os.close(response_write)
    buffer = b''
    sequence = 0
    session = None

    def command(method, params=None, *, target=True):
        nonlocal sequence, buffer
        sequence += 1
        message = {'id': sequence, 'method': method, 'params': params or {}}
        if target and session:
            message['sessionId'] = session
        os.write(command_write, json.dumps(message).encode()+b'\0')
        deadline = time.monotonic()+10
        while time.monotonic() < deadline:
            if b'\0' not in buffer:
                if not select.select([response_read], [], [], .1)[0]:
                    assert process.poll() is None, (tmp_path/'chrome.log').read_text()[-2000:]
                    continue
                chunk = os.read(response_read, 65536)
                assert chunk, 'Chrome closed the DevTools pipe'
                buffer += chunk
            while b'\0' in buffer:
                raw, buffer = buffer.split(b'\0', 1)
                if not raw:
                    continue
                response = json.loads(raw)
                if response.get('id') == sequence:
                    assert 'error' not in response, response
                    return response.get('result', {})
        raise AssertionError(f'Chrome timed out: {method}')

    def evaluate(expression):
        result = command('Runtime.evaluate', {'expression': expression, 'returnByValue': True})
        assert 'exceptionDetails' not in result, result
        return result.get('result', {}).get('value')

    try:
        target = command('Target.createTarget', {'url': 'about:blank'}, target=False)['targetId']
        session = command('Target.attachToTarget', {'targetId': target, 'flatten': True}, target=False)['sessionId']
        command('Emulation.setDeviceMetricsOverride', {'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': False})
        command('Page.navigate', {'url': path if isinstance(path, str) else path.as_uri()})  # a URL or a file
        deadline = time.monotonic()+30
        while time.monotonic() < deadline:
            state = evaluate('({result:document.getElementById("browser-result")?.textContent,key:window.keyRequest,capture:window.captureRequest})')
            if state.get('key'):
                key = state['key']
                code = {'Escape': 27, 'Tab': 9}[key]
                for kind in ('keyDown', 'keyUp'):
                    command('Input.dispatchKeyEvent', {'type': kind, 'key': key, 'code': key, 'windowsVirtualKeyCode': code})
                evaluate('window.keyRequest=null;window.keyResolve()')
            if state.get('capture'):
                png = command('Page.captureScreenshot')['data']
                (tmp_path/(state['capture']+'.png')).write_bytes(base64.b64decode(png))
                evaluate('window.captureRequest=null;window.captureResolve()')
            if state.get('result'):
                break
            time.sleep(.03)
        html = evaluate('document.documentElement.outerHTML')
        (tmp_path/'browser-output.html').write_text(html)
        png = command('Page.captureScreenshot')['data']
        (tmp_path/'workbench.png').write_bytes(base64.b64decode(png))
        return state.get('result')
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        os.close(command_write)
        os.close(response_read)
        log.close()
