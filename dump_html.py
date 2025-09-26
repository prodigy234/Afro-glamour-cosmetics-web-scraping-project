import time
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from webdriver_manager.chrome import ChromeDriverManager

options = Options()
options.add_argument("--headless")
options.add_argument("--no-sandbox")
options.add_argument("--disable-gpu")

driver = webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=options)

url = "https://afroglamourcosmetics.com/collections/all"
driver.get(url)

time.sleep(10)  # wait long enough for JS to load

# Dump first 2000 chars of page source to inspect
html = driver.page_source
print("="*60)
print(html[:2000])
print("="*60)

driver.quit()
