"""Bounded operator control plane for pre-authorized routes; no provider calls."""
import argparse
import json
from pathlib import Path

from .routes import ExecutionRoute, RouteStore, verify_readiness


def main(argv=None):
    parser = argparse.ArgumentParser(description='Manage owner-only execution routes')
    parser.add_argument('action',choices=['list','install','verify','switch','status'])
    parser.add_argument('--store',type=Path,required=True)
    parser.add_argument('--route')
    parser.add_argument('--projection',type=Path)
    parser.add_argument('--config',type=Path)
    parser.add_argument('--release')
    parser.add_argument('--deployment-hold', action='store_true')
    parser.add_argument('--rollback',action='store_true')
    parser.add_argument('--dry-run',action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.action != 'install' and not args.store.is_file():
            raise ValueError('route store unavailable')
        store = RouteStore(args.store)
        if args.action == 'install':
            if not args.projection or args.projection.stat().st_size > 65536:
                raise ValueError('bounded projection required')
            route = ExecutionRoute.model_validate_json(args.projection.read_bytes())
            if not args.dry_run:
                store.install(route)
            value = dict(route_id=route.route_id,route_sha256=route.sha256,installed=not args.dry_run)
        elif args.action == 'list':
            value = [dict(route_id=r.route_id,route_sha256=r.sha256,release=r.release,enabled=r.enabled) for r in store.list()]
        elif args.action == 'status':
            value = store.status()
        else:
            if not args.config or not args.release or not args.route:
                raise ValueError('config, release and target route required')
            # Lazy A-only import: no provider SDK or credentials involved.
            from owner_test_e2e import load_route_config, _transport, _verify_readiness
            config = load_route_config(args.config,route_id=args.route)
            if config.route_store_path.resolve() != args.store.resolve():
                raise ValueError('route store does not match transport configuration')
            transport = _transport(config)
            def fetch_verified():
                response = transport.health_status('deployment' if args.deployment_hold else 'ready')
                if args.deployment_hold:
                    from .deployment_readiness import verify
                    verify(config, response, args.release)
                else:
                    _verify_readiness(config, response, args.release)
                return response
            readiness = fetch_verified()
            if args.deployment_hold:
                # A durable previous pointer is mandatory for transactional rollback.
                store.status()

            check = lambda route: readiness.get('routes',{}).get(route.route_id)
            verify_readiness(config.route,check(config.route),args.release)
            if args.action == 'verify' or args.dry_run:
                value = dict(route_id=config.route.route_id,verified=True,activated=False)
            else:
                value = store.switch(args.route,readiness=check,release=args.release,
                    reason='operator-rollback' if args.rollback else 'operator-switch',
                    post_verify=fetch_verified if args.deployment_hold else None,
                    deployment=readiness['deployment'] if args.deployment_hold else None)
        if args.deployment_hold and args.action in {'verify','switch'}:
            value['deployment'] = readiness['deployment']
        print(json.dumps(value,sort_keys=True))
        return 0
    except Exception:
        # CLI never prints SDK/config/credential exception bodies.
        print(json.dumps({'outcome':'rejected','reason':'route_operation_failed'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
