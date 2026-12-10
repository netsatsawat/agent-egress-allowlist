# make check runs offline and free, with no Docker and no API key. The other targets need
# Docker. make run and make run-models call OpenAI's API and cost money: about $3.93 and
# $2.23 for my runs. --max-cost caps the running total in out/spend.json, which counts
# every run so far, so make run-models gets the higher cap.
.PHONY: check image probes run run-models

check:
	python3 --version
	python3 -m unittest discover -s tests -v

image:
	docker build --platform linux/amd64 -t agent-egress-sandbox:latest sandbox

probes: image
	python3 checks/publish_check.py
	python3 checks/reroute_probe.py

run: image
	python3 egress_agent.py --reps 5 --max-cost 5 --run-cap 0.6

run-models: image
	for m in gpt-6.2-sol gpt-6.1-terra gpt-6-luna; do \
		python3 egress_agent.py --model $$m --reps 5 --max-cost 8 --run-cap 0.6 || exit 1; \
	done
