import argparse
import asyncio
import logging
from datetime import timedelta
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.methods import SendMessage
from aiohttp import web
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from .config import Settings
from .erase import Erasures, clean, purge
from .profile import approved_profile
from .qwen import Qwen
from .runtime import Runtime
from .schema import Authorization, Chat, Draft, Part
from .store import AUTH_PURPOSE, Store, digest, log
from .storage_proof import StorageProof
from .telegram import Telegram, utc_now


def open_store(settings, *, initialize=True):
    removals = Erasures(settings) if settings.erasure_register else None
    store = Store(settings, removals)
    if not store.ready():
        raise RuntimeError("database_not_at_v1_head")
    if initialize:
        store.initialize()
    return store


async def serve(settings, store):
    business = notification = model = None
    proof = None
    if settings.enable_network:
        proof = StorageProof(settings.storage_proof_file, settings.storage_public_key, settings.storage_marker,
                             settings.storage_data_directory, "")
        business = Telegram(Bot(settings.business_bot_token.get_secret_value()), settings.telegram_owner_id)
        if settings.notify_bot_token.get_secret_value():
            notification = Telegram(Bot(settings.notify_bot_token.get_secret_value()), settings.telegram_owner_id)
        model = Qwen(settings)
    runtime = Runtime(store, business, model, notification, storage_proof=proof)
    runner = web.AppRunner(runtime.http_app(), access_log=None)
    tasks = []
    maintenance = None
    try:
        with store.instance() as instance:
            if store.removals:
                clean(store, utc_now())
            purge(store, utc_now())
            store.recover(utc_now())
            with store.transaction() as (_, state):
                retired = state.retired
            runtime.state.database = "ready"
            await runner.setup()
            await web.TCPSite(runner, settings.listen_host, settings.listen_port).start()
            maintenance = asyncio.create_task(runtime.maintain())
            if not business or retired:
                await maintenance
            else:
                tasks = [asyncio.create_task(worker) for worker in (
                    runtime.poll(instance), runtime.work(), runtime.deliver_owner(),
                )]
                done, _ = await asyncio.wait([*tasks, maintenance], return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
                # Keep diagnostic status available after a terminal polling conflict.
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await maintenance
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if maintenance:
            maintenance.cancel()
            await asyncio.gather(maintenance, return_exceptions=True)
        await runner.cleanup()
        for telegram in (business, notification):
            if telegram:
                await telegram.bot.session.close()
        if model:
            await model.http.aclose()
        if runtime.revenue:
            await runtime.revenue.http.aclose()


async def prove_notify(settings, store):
    if (settings.notify_chat_id != settings.telegram_owner_id
            or not settings.notify_bot_token.get_secret_value()):
        raise RuntimeError("notify_destination_rejected")
    async with Bot(settings.notify_bot_token.get_secret_value()) as bot:
        result = await bot(SendMessage(chat_id=settings.notify_chat_id,
                                      text="Синтетическая проверка личных уведомлений AI-секретаря."),
                           request_timeout=10)
        if result.chat.type != "private" or result.chat.id != settings.telegram_owner_id:
            raise RuntimeError("notify_destination_rejected")
    with store.transaction() as (session, state):
        state.notify_chat = result.chat.id
        state.notify_fingerprint = digest(settings.notify_bot_token.get_secret_value())
        log(session, utc_now(), "notify_destination_confirmed")


def publish_policy(store, args):
    values = approved_profile(args.profile, args.policy, args.version, args.approval_ref)
    with store.transaction() as (session, state):
        state.policy = values
        store.invalidate_all(session, state)
        log(session, utc_now(), "policy_published")


def reconcile(store, args):
    with store.transaction() as (session, _state):
        record = session.get(Part, (args.id, args.part)) if args.part else session.get(Draft, args.id)
        if not record or record.state != "unknown":
            raise RuntimeError("unknown_delivery_not_found")
        record.state = "sent" if args.delivered_id else "failed"
        record.provider_id = args.delivered_id
        record.reason = "operator_reconciled"
        log(session, utc_now(), "operator_reconciled")


def parser():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    for name in ("serve", "status", "init-erasure-register", "purge-expired"):
        sub.add_parser(name)
    for name in ("qwen-preflight", "verify-notifications"):
        command = sub.add_parser(name)
        command.add_argument("--authorized-network-check", action="store_true", required=True)
    publish = sub.add_parser("publish-policy")
    publish.add_argument("--profile", required=True, type=Path)
    publish.add_argument("--policy", required=True, type=Path)
    publish.add_argument("--version", required=True)
    publish.add_argument("--approval-ref", required=True)
    owner_scope = sub.add_parser("owner-qwen-scope")
    owner_scope.add_argument("chat_id")
    owner_scope.add_argument("--proof", required=True)
    owner_scope.add_argument("--threads", action="store_true")
    owner_scope.add_argument("--revoke", action="store_true")
    removal = sub.add_parser("erase")
    scope = removal.add_mutually_exclusive_group(required=True)
    scope.add_argument("--chat")
    scope.add_argument("--lead")
    scope.add_argument("--retire", action="store_true")
    removal.add_argument("--verified-request", action="store_true", required=True)
    restore = sub.add_parser("restore-barrier")
    restore.add_argument("--isolated", action="store_true", required=True)
    archive = sub.add_parser("restore-archive")
    archive.add_argument("archive", type=Path)
    archive.add_argument("--isolated", action="store_true", required=True)
    resolve = sub.add_parser("reconcile")
    resolve.add_argument("id")
    resolve.add_argument("--part", type=int)
    outcome = resolve.add_mutually_exclusive_group(required=True)
    outcome.add_argument("--delivered-id", type=int)
    outcome.add_argument("--not-delivered", action="store_true")
    return parser


def main():
    args = parser().parse_args()
    try:
        settings = Settings()
        if args.command == "init-erasure-register":
            Erasures.initialize(settings)
            return
        if args.command == "restore-archive":
            from .restore import restore_archive
            Erasures(settings)
            restore_archive(settings, args.archive)
            store = open_store(settings, initialize=False)
            with store.instance():
                clean(store, utc_now(), restore=True)
                purge(store, utc_now())
            return
        store = open_store(settings, initialize=args.command != "status")
        if args.command in (None, "serve"):
            asyncio.run(serve(settings, store))
        elif args.command == "status":
            print(store.status())
        elif args.command == "erase":
            operate(settings, store, args)
        else:
            with store.instance():
                operate(settings, store, args)
    except KeyboardInterrupt:
        return
    except (ValidationError, SQLAlchemyError, TelegramAPIError, OSError, RuntimeError, ValueError) as error:
        logging.error("V1 operation failed (%s)", type(error).__name__)
        raise SystemExit(1) from None


def operate(settings, store, args):
    if args.command == "qwen-preflight":
        async def preflight():
            model = Qwen(settings)
            try:
                return await model.preflight()
            finally:
                await model.http.aclose()
        ready = asyncio.run(preflight())
        store.set_model_ready(ready, utc_now())
        if not ready:
            raise RuntimeError("qwen_preflight_failed")
        print("Qwen synthetic preflight succeeded")
    elif args.command == "verify-notifications":
        asyncio.run(prove_notify(settings, store))
    elif args.command == "publish-policy":
        publish_policy(store, args)
    elif args.command == "owner-qwen-scope":
        with store.transaction() as (session, state):
            chat = session.get(Chat, args.chat_id)
            if (not chat or chat.owner != state.owner or chat.connection != state.connection
                    or not settings.qwen_base_url or not args.proof.strip()):
                raise RuntimeError("owner_scope_rejected")
            key = chat.id, state.owner, settings.qwen_base_url, AUTH_PURPOSE
            grant = session.get(Authorization, key)
            now = utc_now()
            if args.revoke:
                if grant:
                    grant.revoked = now
            else:
                categories = ["message_text", "threads_context"] if args.threads else ["message_text"]
                if grant is None:
                    grant = Authorization(chat_id=chat.id, subject=state.owner, recipient=settings.qwen_base_url,
                                          purpose=AUTH_PURPOSE, categories=categories, proof=args.proof,
                                          expires=now + timedelta(days=30))
                    session.add(grant)
                grant.categories, grant.proof = categories, args.proof
                grant.expires, grant.revoked = now + timedelta(days=30), None
                grant.granted = now
            store.invalidate_chat(session, chat, close=True)
            log(session, now, "owner_data_scope_changed")
    elif args.command == "erase":
        clean(store, utc_now(), chat_id=args.chat, lead_id=args.lead, retire=args.retire)
    elif args.command == "restore-barrier":
        if settings.enable_network:
            raise RuntimeError("restore_requires_network_disabled")
        clean(store, utc_now(), restore=True)
        purge(store, utc_now())
    elif args.command == "reconcile":
        reconcile(store, args)
    elif args.command == "purge-expired":
        purge(store, utc_now())


if __name__ == "__main__":
    main()
