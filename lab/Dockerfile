FROM hashicorp/terraform@sha256:6d6999dfef9c3b8c2e2b34bd13cd8c5f856b17565933d505c62add4893891a0f AS tf
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
COPY --from=tf /bin/terraform /usr/local/bin/terraform
COPY driver.py /lab.py
USER 65532:65532
ENV HOME=/tmp CHECKPOINT_DISABLE=1 TF_IN_AUTOMATION=1
ENTRYPOINT ["python","-I","-B","/lab.py"]
