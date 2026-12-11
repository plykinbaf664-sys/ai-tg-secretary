"""Initial Telegram Business V1 schema."""
from alembic import op

revision = "v1_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE audit (
	id SERIAL NOT NULL,
	at TIMESTAMP WITH TIME ZONE NOT NULL,
	code VARCHAR(64) NOT NULL,
	PRIMARY KEY (id)
)""")
    op.execute('CREATE INDEX ix_audit_at ON audit (at)')
    op.execute('CREATE INDEX ix_audit_code ON audit (code)')
    op.execute("""CREATE TABLE chats (
	id VARCHAR(32) NOT NULL,
	owner BIGINT NOT NULL,
	connection TEXT NOT NULL,
	telegram_id BIGINT NOT NULL,
	name TEXT,
	username TEXT,
	version INTEGER NOT NULL,
	paused BOOLEAN NOT NULL,
	manual BOOLEAN NOT NULL,
	last_incoming TIMESTAMP WITH TIME ZONE,
	batch_start TIMESTAMP WITH TIME ZONE,
	batch_due TIMESTAMP WITH TIME ZONE,
	batch_ids JSON NOT NULL,
	seen BOOLEAN NOT NULL,
	replied BOOLEAN NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (owner, connection, telegram_id)
)""")
    op.execute("""CREATE TABLE control (
	id SERIAL NOT NULL,
	owner BIGINT NOT NULL,
	owner_chat BIGINT,
	notify_chat BIGINT,
	notify_fingerprint VARCHAR(64),
	connection TEXT,
	candidates JSON NOT NULL,
	enabled BOOLEAN NOT NULL,
	can_reply BOOLEAN NOT NULL,
	mode VARCHAR(16) NOT NULL,
	paused BOOLEAN NOT NULL,
	retired BOOLEAN NOT NULL,
	revision INTEGER NOT NULL,
	policy JSON NOT NULL,
	"offset" BIGINT,
	epoch INTEGER NOT NULL,
	received_at TIMESTAMP WITH TIME ZONE,
	poll_at TIMESTAMP WITH TIME ZONE,
	poll_state VARCHAR(64) NOT NULL,
	qwen_ready BOOLEAN NOT NULL,
	qwen_fingerprint VARCHAR(64),
	PRIMARY KEY (id)
)""")
    op.execute("""CREATE TABLE authorizations (
	chat_id VARCHAR(32) NOT NULL,
	subject BIGINT NOT NULL,
	recipient TEXT NOT NULL,
	purpose TEXT NOT NULL,
	categories JSON NOT NULL,
	proof TEXT NOT NULL,
	granted TIMESTAMP WITH TIME ZONE,
	source_message_id BIGINT,
	expires TIMESTAMP WITH TIME ZONE NOT NULL,
	revoked TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (chat_id, subject, recipient, purpose),
	FOREIGN KEY(chat_id) REFERENCES chats (id) ON DELETE CASCADE
)""")
    op.execute("""CREATE TABLE drafts (
	id VARCHAR(32) NOT NULL,
	chat_id VARCHAR(32) NOT NULL,
	version INTEGER NOT NULL,
	revision INTEGER NOT NULL,
	mode VARCHAR(16) NOT NULL,
	state VARCHAR(20) NOT NULL,
	reason VARCHAR(64),
	evidence JSON NOT NULL,
	decision JSON,
	text TEXT,
	first BOOLEAN NOT NULL,
	created TIMESTAMP WITH TIME ZONE NOT NULL,
	expires TIMESTAMP WITH TIME ZONE NOT NULL,
	due TIMESTAMP WITH TIME ZONE NOT NULL,
	retries INTEGER NOT NULL,
	attempt_at TIMESTAMP WITH TIME ZONE,
	provider_id BIGINT,
	approved_hash VARCHAR(64),
	owner_delivery VARCHAR(16),
	owner_due TIMESTAMP WITH TIME ZONE,
	owner_retries INTEGER NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (chat_id, version),
	FOREIGN KEY(chat_id) REFERENCES chats (id) ON DELETE CASCADE
)""")
    op.execute('CREATE INDEX ix_drafts_state ON drafts (state)')
    op.execute("""CREATE TABLE events (
	epoch INTEGER NOT NULL,
	update_id BIGINT NOT NULL,
	chat_id VARCHAR(32),
	kind VARCHAR(32) NOT NULL,
	recorded TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (epoch, update_id),
	FOREIGN KEY(chat_id) REFERENCES chats (id) ON DELETE CASCADE
)""")
    op.execute('CREATE INDEX ix_events_chat_id ON events (chat_id)')
    op.execute('CREATE INDEX ix_events_recorded ON events (recorded)')
    op.execute("""CREATE TABLE facts (
	id SERIAL NOT NULL,
	chat_id VARCHAR(32) NOT NULL,
	kind VARCHAR(16) NOT NULL,
	topic TEXT NOT NULL,
	value TEXT NOT NULL,
	status VARCHAR(16) NOT NULL,
	evidence JSON NOT NULL,
	created TIMESTAMP WITH TIME ZONE NOT NULL,
	invalid BOOLEAN NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(chat_id) REFERENCES chats (id) ON DELETE CASCADE
)""")
    op.execute('CREATE INDEX ix_facts_chat_id ON facts (chat_id)')
    op.execute("""CREATE TABLE leads (
	id VARCHAR(32) NOT NULL,
	lead_source VARCHAR(32) NOT NULL,
	communication_channel VARCHAR(16) NOT NULL,
	source_confidence VARCHAR(32) NOT NULL,
	external_source_id TEXT NOT NULL,
	payload JSON NOT NULL,
	body_hash VARCHAR(64) NOT NULL,
	created TIMESTAMP WITH TIME ZONE NOT NULL,
	chat_id VARCHAR(32),
	linked_telegram_chat_id BIGINT,
	PRIMARY KEY (id),
	UNIQUE (external_source_id),
	UNIQUE (chat_id),
	FOREIGN KEY(chat_id) REFERENCES chats (id) ON DELETE CASCADE
)""")
    op.execute("""CREATE TABLE message_versions (
	chat_id VARCHAR(32) NOT NULL,
	message_id BIGINT NOT NULL,
	version INTEGER NOT NULL,
	recorded TIMESTAMP WITH TIME ZONE NOT NULL,
	author VARCHAR(16) NOT NULL,
	text TEXT,
	deleted BOOLEAN NOT NULL,
	PRIMARY KEY (chat_id, message_id, version),
	FOREIGN KEY(chat_id) REFERENCES chats (id) ON DELETE CASCADE
)""")
    op.execute("""CREATE TABLE messages (
	chat_id VARCHAR(32) NOT NULL,
	id BIGINT NOT NULL,
	version INTEGER NOT NULL,
	sent TIMESTAMP WITH TIME ZONE NOT NULL,
	changed TIMESTAMP WITH TIME ZONE,
	author VARCHAR(16) NOT NULL,
	text TEXT,
	attachment VARCHAR(32),
	deleted BOOLEAN NOT NULL,
	PRIMARY KEY (chat_id, id),
	FOREIGN KEY(chat_id) REFERENCES chats (id) ON DELETE CASCADE
)""")
    op.execute('CREATE INDEX message_history ON messages (chat_id, sent, id)')
    op.execute("""CREATE TABLE budget (
	draft_id VARCHAR(32) NOT NULL,
	chat_id VARCHAR(32) NOT NULL,
	at TIMESTAMP WITH TIME ZONE NOT NULL,
	reserved INTEGER NOT NULL,
	used INTEGER,
	PRIMARY KEY (draft_id),
	FOREIGN KEY(draft_id) REFERENCES drafts (id) ON DELETE CASCADE,
	FOREIGN KEY(chat_id) REFERENCES chats (id) ON DELETE CASCADE
)""")
    op.execute('CREATE INDEX ix_budget_at ON budget (at)')
    op.execute('CREATE INDEX ix_budget_chat_id ON budget (chat_id)')
    op.execute("""CREATE TABLE cards (
	id VARCHAR(96) NOT NULL,
	chat_id VARCHAR(32),
	lead_id VARCHAR(32),
	created TIMESTAMP WITH TIME ZONE NOT NULL,
	kind VARCHAR(24) NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(chat_id) REFERENCES chats (id) ON DELETE CASCADE,
	FOREIGN KEY(lead_id) REFERENCES leads (id) ON DELETE CASCADE
)""")
    op.execute('CREATE INDEX ix_cards_chat_id ON cards (chat_id)')
    op.execute('CREATE INDEX ix_cards_lead_id ON cards (lead_id)')
    op.execute("""CREATE TABLE handoff_receipts (
	key VARCHAR(128) NOT NULL,
	body_hash VARCHAR(64) NOT NULL,
	lead_id VARCHAR(32) NOT NULL,
	PRIMARY KEY (key),
	FOREIGN KEY(lead_id) REFERENCES leads (id) ON DELETE CASCADE
)""")
    op.execute('CREATE INDEX ix_handoff_receipts_lead_id ON handoff_receipts (lead_id)')
    op.execute("""CREATE TABLE link_codes (
	digest VARCHAR(64) NOT NULL,
	lead_id VARCHAR(32) NOT NULL,
	applicant VARCHAR(32),
	confirmation VARCHAR(32),
	expires TIMESTAMP WITH TIME ZONE NOT NULL,
	closed BOOLEAN NOT NULL,
	PRIMARY KEY (digest),
	FOREIGN KEY(lead_id) REFERENCES leads (id) ON DELETE CASCADE,
	FOREIGN KEY(applicant) REFERENCES chats (id) ON DELETE CASCADE,
	UNIQUE (confirmation)
)""")
    op.execute('CREATE INDEX ix_link_codes_lead_id ON link_codes (lead_id)')
    op.execute("""CREATE TABLE card_parts (
	card_id VARCHAR(96) NOT NULL,
	number INTEGER NOT NULL,
	text TEXT NOT NULL,
	state VARCHAR(16) NOT NULL,
	reason VARCHAR(64),
	due TIMESTAMP WITH TIME ZONE NOT NULL,
	attempted TIMESTAMP WITH TIME ZONE,
	retries INTEGER NOT NULL,
	provider_id BIGINT,
	PRIMARY KEY (card_id, number),
	FOREIGN KEY(card_id) REFERENCES cards (id) ON DELETE CASCADE
)""")
    op.execute('CREATE INDEX ix_card_parts_state ON card_parts (state)')


def downgrade():
    op.drop_table('card_parts')
    op.drop_table('link_codes')
    op.drop_table('handoff_receipts')
    op.drop_table('cards')
    op.drop_table('budget')
    op.drop_table('messages')
    op.drop_table('message_versions')
    op.drop_table('leads')
    op.drop_table('facts')
    op.drop_table('events')
    op.drop_table('drafts')
    op.drop_table('authorizations')
    op.drop_table('control')
    op.drop_table('chats')
    op.drop_table('audit')
