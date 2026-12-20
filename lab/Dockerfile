FROM hashicorp/terraform@sha256:880e7eeb8da8be56de88fbcd2576b5776f140a829c60e22154c2e43d67564c4e AS tf
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY --from=tf /bin/terraform /usr/local/bin/terraform
COPY driver.py /lab.py
USER 65532:65532
ENV HOME=/tmp CHECKPOINT_DISABLE=1 TF_IN_AUTOMATION=1
ENTRYPOINT ["python","-I","-B","/lab.py"]
