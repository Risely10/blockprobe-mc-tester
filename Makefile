VENV_PY = .venv/bin/python
PYTEST = .venv/bin/pytest
STREAMLIT = .venv/bin/streamlit

.PHONY: proxy proxy-test venv test up down logs bench-vanilla bench-paper bench-tuned bench-proxy-fault fuzz report dashboard clean

proxy:
	$(MAKE) -C proxy

proxy-test:
	$(MAKE) -C proxy test

venv:
	/opt/homebrew/bin/python3.12 -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -r requirements.txt

test: proxy-test
	$(PYTEST) -v tests/test_protocol.py tests/test_proxy_cli.py tests/test_rcon_and_db.py tests/test_sql_analytics.py tests/test_dashboard.py

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f --tail=100

bench-vanilla:
	BLOCKPROBE_DB_DSN=postgresql://blockprobe:blockprobe@127.0.0.1:5432/blockprobe \
	$(VENV_PY) -m probe.load_runner --profile vanilla-default --max-bots 60 --step 10 --hold-seconds 6

bench-paper:
	BLOCKPROBE_DB_DSN=postgresql://blockprobe:blockprobe@127.0.0.1:5432/blockprobe \
	$(VENV_PY) -m probe.load_runner --profile paper-default --max-bots 80 --step 10 --hold-seconds 6

bench-tuned:
	BLOCKPROBE_DB_DSN=postgresql://blockprobe:blockprobe@127.0.0.1:5432/blockprobe \
	$(VENV_PY) -m probe.load_runner --profile paper-tuned --max-bots 100 --step 10 --hold-seconds 6

fuzz:
	BLOCKPROBE_DB_DSN=postgresql://blockprobe:blockprobe@127.0.0.1:5432/blockprobe \
	$(VENV_PY) -m probe.fuzzer --count 1000 --seed 42

bench-proxy-fault:
	BLOCKPROBE_DB_DSN=postgresql://blockprobe:blockprobe@127.0.0.1:5432/blockprobe \
	$(VENV_PY) -m probe.proxy_fault_runner --delay-ms 40 --jitter-ms 15 --max-bots 30 --step 10 --hold-seconds 5

report:
	BLOCKPROBE_DB_DSN=postgresql://blockprobe:blockprobe@127.0.0.1:5432/blockprobe \
	$(VENV_PY) -m probe.suite

dashboard:
	BLOCKPROBE_DB_DSN=postgresql://blockprobe:blockprobe@127.0.0.1:5432/blockprobe \
	$(STREAMLIT) run dashboard/app.py

clean:
	$(MAKE) -C proxy clean
	rm -rf .pytest_cache .hypothesis
