-- Fact-level semantic retrieval.
--
-- Facts were ranked lexically only, so a question about "my dog" could not
-- find the fact "we have a beagle called Pippin", and a chat full of one kind
-- of fact pushed everything else out of the prompt.
--
-- The vector is copied from the source message's embedding at write time, so
-- this costs no extra embedding request. Nullable: old rows and rows without
-- a source message keep working on the lexical path.

ALTER TABLE memory_facts
  ADD COLUMN IF NOT EXISTS embedding vector(384);

CREATE INDEX IF NOT EXISTS memory_facts_embedding_idx
  ON memory_facts USING ivfflat (embedding vector_cosine_ops)
  WITH (lists = 100);
