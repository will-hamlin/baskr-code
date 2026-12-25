import logging

# HTTPX logs full request URLs at INFO, including query terms and credentials.
logging.getLogger("httpx").setLevel(logging.WARNING)
