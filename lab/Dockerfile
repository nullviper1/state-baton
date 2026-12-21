FROM hashicorp/terraform@sha256:6d6999dfef9c3b8c2e2b34bd13cd8c5f856b17565933d505c62add4893891a0f AS tf
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY --from=tf /bin/terraform /usr/local/bin/terraform
COPY driver.py /lab.py
USER 65532:65532
ENV HOME=/tmp CHECKPOINT_DISABLE=1 TF_IN_AUTOMATION=1
ENTRYPOINT ["python","-I","-B","/lab.py"]
