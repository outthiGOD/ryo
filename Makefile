.PHONY: test lint install uninstall

test:
	python3 -m unittest discover -s tests -v

lint:
	sh -n install.sh
	sh -n uninstall.sh
	python3 -m py_compile runtime.py addons.py install_time.py install_context.py context_bridge.py document_style.py install_markitdown.py markitdown_bridge.py tests/*.py

install:
	./install.sh

uninstall:
	./uninstall.sh
