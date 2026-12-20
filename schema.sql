CREATE TABLE groups (
	id INTEGER NOT NULL,
	timezone VARCHAR NOT NULL,
	offsets JSON NOT NULL,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (id)
);

CREATE TABLE telegram_dm (
	id BIGINT NOT NULL,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (id)
);

CREATE TABLE reminders_sent (
	id INTEGER NOT NULL,
	task_id INTEGER NOT NULL,
	due BIGINT NOT NULL,
	"offset" INTEGER NOT NULL,
	channel VARCHAR NOT NULL,
	payload JSON NOT NULL,
	attempts INTEGER,
	retry_at BIGINT,
	state VARCHAR,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (task_id, due, "offset", channel)
);

CREATE INDEX ix_reminders_sent_retry_at ON reminders_sent (retry_at);

CREATE TABLE channel_settings (
	group_id INTEGER NOT NULL,
	guild BIGINT,
	discord BIGINT,
	telegram BIGINT,
	enabled JSON NOT NULL,
	link VARCHAR,
	expires BIGINT,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (group_id),
	FOREIGN KEY(group_id) REFERENCES groups (id),
	UNIQUE (guild),
	UNIQUE (telegram),
	UNIQUE (link)
);

CREATE TABLE members (
	id INTEGER NOT NULL,
	group_id INTEGER NOT NULL,
	name VARCHAR NOT NULL,
	discord BIGINT,
	telegram BIGINT,
	email VARCHAR,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (group_id, discord),
	UNIQUE (group_id, telegram),
	UNIQUE (group_id, email),
	FOREIGN KEY(group_id) REFERENCES groups (id)
);

CREATE TABLE tasks (
	id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
	group_id INTEGER NOT NULL,
	title VARCHAR NOT NULL,
	description VARCHAR,
	due BIGINT NOT NULL,
	recurrence VARCHAR,
	anchor INTEGER,
	offsets JSON,
	channels JSON,
	status VARCHAR,
	processed BOOLEAN NOT NULL,
	turn INTEGER,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	FOREIGN KEY(group_id) REFERENCES groups (id)
);

CREATE TABLE task_rotation (
	task_id INTEGER NOT NULL,
	position INTEGER NOT NULL,
	member_id INTEGER NOT NULL,
	created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
	PRIMARY KEY (task_id, position),
	FOREIGN KEY(task_id) REFERENCES tasks (id),
	FOREIGN KEY(member_id) REFERENCES members (id)
);

