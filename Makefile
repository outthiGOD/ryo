.PHONY: test lint install uninstall clean

test:
	PYTHONPATH=src python3 -c 'import tomllib, ryo; assert tomllib.load(open("pyproject.toml", "rb"))["project"]["version"] == ryo.__version__'
	PYTHONPATH=src python3 -m unittest discover -s tests -v

lint:
	bash -n install.sh
	bash -n uninstall.sh
	bash -n completions/ryo.bash
	python3 -m py_compile src/ryo/*.py tests/*.py

install:
	./install.sh

uninstall:
	./uninstall.sh

clean:
	find . -name "__pycache__" -exec rm -rf {} +
	rm -rf .pytest_cache build dist src/*.egg-info
