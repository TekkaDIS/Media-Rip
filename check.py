import socket
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path='/usr/bin/chromium',args=['--no-proxy-server','--no-sandbox'])
    page=browser.new_page()
    page.set_default_timeout(12000)
    page.goto('http://'+socket.gethostbyname(socket.gethostname())+':3000/')
    print(page.title())
    for w,user,status in [(1280,'BarackObama','266031293945503744'),(375,'elonmusk','1585341984679469056')]:
        page.set_viewport_size(dict(width=w,height=800))
        page.fill('input',f'https://x.com/{user}/status/{status}')
        page.click('.go')
        page.wait_for_function("!document.querySelector('.go').disabled")
        print(page.inner_text('#message'),page.evaluate('document.body.scrollWidth'),page.locator('.save').all_text_contents(),flush=True)
        if page.locator('.save').count():
            with page.expect_download() as d: page.locator('.save').first.click()
            print(d.value.suggested_filename,d.value.path().stat().st_size)
    browser.close()
