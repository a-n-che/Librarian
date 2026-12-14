from alembic import context


def run():
    # db.migrate owns the transaction and acquires the deployment lock first.
    connection = context.config.attributes["connection"]
    context.configure(connection=connection, transactional_ddl=True)
    with context.begin_transaction():
        context.run_migrations()


run()
