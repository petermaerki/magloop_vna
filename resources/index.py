from js import document
from resources import lazyload

from magloop_vna import main

lazyload.load("div#page_vna", "./resources/page_vna.html")

main.main(auto_connect_flag=False)
document.getElementById("output").innerText = "magloop_vna.main.main() executed"

loading = document.getElementById("loading")
if loading is not None:
    loading.close()
