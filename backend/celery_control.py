"""Celery remote control with a worker queue that survives a reconnect.

EXAMCRAFT-357: Celery 5.7 declares the worker's control queue
(``<hostname>.celery.pidbox``) exclusive by default. After a dropped
connection RabbitMQ keeps the old one, and with it the lock, until it misses
the heartbeats. The reconnecting worker then got 405 RESOURCE_LOCKED, a
channel error Celery does not retry by default, and exited
(https://github.com/celery/celery/issues/11308).

A non-exclusive queue is no substitute: the worker would share it with the
consumer of the dropped connection, and RabbitMQ would hand that one part of
the commands. The settings ``control_queue_exclusive`` and
``control_queue_durable`` also change the reply queues of
``control.inspect()``, which then lose replies.
"""

from uuid import uuid4

from celery.app.control import Control
from kombu.pidbox import Mailbox


class ReconnectSafeMailbox(Mailbox):
    """Mailbox that gives the worker a new control queue per connection."""

    def get_queue(self, hostname):
        # Called for every declaration. The name is free to vary: commands go
        # through a fanout exchange and each node filters by destination.
        queue = super().get_queue(hostname)
        queue.name = f"{queue.name}.{uuid4().hex}"
        return queue


class ReconnectSafeControl(Control):
    Mailbox = ReconnectSafeMailbox
