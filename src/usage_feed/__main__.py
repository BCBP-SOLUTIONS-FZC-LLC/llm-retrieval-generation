"""Run the receiver: ``python -m usage_feed``.

Environment: ``USAGE_TOPIC_ARN``, ``AWS_REGION``, ``AWS_ENDPOINT_URL``, ``PORT``.
"""

from __future__ import annotations

import os

import uvicorn
from eventcommon.publisher import SNSConfig, SNSPublisher

from usage_feed.app import create_app


def main() -> None:
    """Build the SNS publisher from the environment and serve."""
    config = SNSConfig(
        topic_arn=os.environ["USAGE_TOPIC_ARN"],
        region=os.environ.get("AWS_REGION", "eu-west-1"),
        endpoint_url=os.environ.get("AWS_ENDPOINT_URL") or None,
    )
    uvicorn.run(
        create_app(SNSPublisher(config)), host="0.0.0.0", port=int(os.environ.get("PORT", "4319"))
    )  # noqa: S104


if __name__ == "__main__":
    main()
