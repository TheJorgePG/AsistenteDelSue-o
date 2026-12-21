import os
import re
import time
import uuid
import logging
import unicodedata
from app.services.bedrock import BedrockModel
from app.services.pdf_parser import PDFParserService
from app.services.rag import SleepGuideRetriever
from app.services.vector_rag import PgVectorSleepGuideRetriever
from app.services.observability import log_event, record_chat_event


class AIGenerationError(RuntimeError):
    pass


logger = logging.getLogger("asistente_sueno")

class AIAssistantService:
    def __init__(self):
        indexing_started = time.perf_counter()
        pdf_path = os.getenv("SLEEP_GUIDE_PDF", "app/data/documento_sueno.pdf")
        parser = PDFParserService(pdf_path=pdf_path)
        pages = parser.extract_pages()
        top_k = int(os.getenv("RAG_TOP_K", "2"))
        backend = os.getenv("RAG_BACKEND", "pgvector").lower()
        if backend == "pgvector":
            self.model = BedrockModel(
                generation_model=os.getenv(
                    "BEDROCK_GENERATION_MODEL", "amazon.nova-micro-v1:0"
                ),
                embedding_model=os.getenv(
                    "BEDROCK_EMBEDDING_MODEL", "amazon.titan-embed-text-v2:0"
                ),
                aws_region=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION"),
            )
            self.retriever = PgVectorSleepGuideRetriever(
                pages,
                embedder=self.model,
                top_k=top_k,
            )
        elif backend == "tfidf":
            self.model = None
            self.retriever = SleepGuideRetriever(pages, top_k=top_k)
        else:
            raise ValueError(f"RAG_BACKEND no soportado: {backend}")
        self.confidence_threshold = float(
            os.getenv("RAG_CONFIDENCE_THRESHOLD", "0.55")
        )
        if not 0 <= self.confidence_threshold <= 1:
            raise ValueError("RAG_CONFIDENCE_THRESHOLD debe estar entre 0 y 1")
        log_event(
            logging.INFO,
            "rag_index_ready",
            chunks_available=self.retriever.chunk_count,
            top_k=self.retriever.top_k,
            threshold_percent=round(self.confidence_threshold * 100, 2),
            duration_ms=round((time.perf_counter() - indexing_started) * 1000, 2),
        )

    def consultar_asistente(
        self,
        pregunta_usuario: str,
        datos_sueno_usuario: str = "",
        conversation_id: str | None = None,
    ) -> dict:
        trace_id = str(uuid.uuid4())
        conversation_id = conversation_id or trace_id
        started = time.perf_counter()
        normalized_question = unicodedata.normalize("NFKD", pregunta_usuario.lower())
        normalized_question = "".join(
            character for character in normalized_question
            if not unicodedata.combining(character)
        )
        direct_rejection = bool(
            re.search(r"\b(cuenta|contar|enumera|enumerar)\b", normalized_question)
            and re.search(r"\b(millon|millones|1000000|1\.000\.000)\b", normalized_question)
        )
        retrieved = [] if direct_rejection else self.retriever.retrieve(pregunta_usuario)
        confidence = retrieved[0].similarity if retrieved else 0.0
        retrieval_ms = (time.perf_counter() - started) * 1000
        accepted = bool(retrieved) and confidence >= self.confidence_threshold * 100
        rejection_reason = (
            "solicitud_fuera_de_alcance" if direct_rejection
            else "similitud_inferior_al_umbral" if not accepted
            else None
        )
        log_event(
            logging.INFO,
            "rag_retrieval",
            trace_id=trace_id,
            conversation_id=conversation_id,
            similarity_percent=confidence,
            threshold_percent=round(self.confidence_threshold * 100, 2),
            chunks_available=self.retriever.chunk_count,
            chunks_selected=len(retrieved) if accepted else 0,
            accepted=accepted,
            rejection_reason=rejection_reason,
            duration_ms=round(retrieval_ms, 2),
        )

        if not accepted:
            timings = {"retrieval": round(retrieval_ms, 2), "total": round(
                (time.perf_counter() - started) * 1000, 2
            )}
            record_chat_event(
                conversation_id=conversation_id,
                accepted=False,
                confidence=confidence,
                timings_ms=timings,
            )
            return {
                "respuesta_asistente": (
                    "No tengo información suficiente en la guía del sueño para "
                    "responder a esa pregunta. Puedo ayudarte con hábitos, duración "
                    "y calidad del descanso."
                ),
                "rechazada": True,
                "motivo_rechazo": rejection_reason,
                "confianza_similitud": confidence,
                "umbral_confianza": round(self.confidence_threshold * 100, 2),
                "fragmentos_recuperados": 0,
                "paginas_fuente": [],
                "tiempos_ms": timings,
                "trace_id": trace_id,
            }

        if self.model is None:
            timings = {
                "retrieval": round(retrieval_ms, 2),
                "total": round((time.perf_counter() - started) * 1000, 2),
            }
            record_chat_event(
                conversation_id=conversation_id,
                accepted=True,
                confidence=confidence,
                timings_ms=timings,
                error=True,
            )
            log_event(
                logging.ERROR,
                "rag_generation_unavailable",
                trace_id=trace_id,
                conversation_id=conversation_id,
                reason="bedrock_not_configured_for_backend",
            )
            raise AIGenerationError(
                "La generación con Amazon Bedrock requiere RAG_BACKEND=pgvector"
            )

        context = "\n\n".join(
            f"[Página {chunk.page}] {chunk.text}" for chunk in retrieved
        )
        prompt = f"""
        Eres un asistente del sueño. Contesta en español, de forma breve y concreta,
        usando únicamente la información de la guía incluida abajo. Si no permite
        responder, dilo claramente y no rellenes los huecos. Rechaza peticiones que
        no estén relacionadas con el sueño. No diagnostiques ni sustituyas a un
        profesional sanitario. No inventes datos.

        Fragmentos relevantes:
        {context}

        Datos de sueño aportados por el usuario: {datos_sueno_usuario}
        Pregunta: {pregunta_usuario}
        """

        generation_started = time.perf_counter()
        try:
            response = self.model.generate_content(prompt)
            answer = response.text
            if not answer:
                raise ValueError("Amazon Bedrock devolvió una respuesta vacía")
        except Exception as error:
            generation_ms = (time.perf_counter() - generation_started) * 1000
            timings = {
                "retrieval": round(retrieval_ms, 2),
                "generation": round(generation_ms, 2),
                "total": round((time.perf_counter() - started) * 1000, 2),
            }
            record_chat_event(
                conversation_id=conversation_id,
                accepted=True,
                confidence=confidence,
                timings_ms=timings,
                error=True,
            )
            logger.error(
                "Fallo al generar respuesta de Bedrock (trace_id=%s, tipo=%s)",
                trace_id,
                type(error).__name__,
            )
            raise AIGenerationError("No se pudo generar la respuesta") from error

        generation_ms = (time.perf_counter() - generation_started) * 1000
        timings = {
            "retrieval": round(retrieval_ms, 2),
            "generation": round(generation_ms, 2),
            "total": round((time.perf_counter() - started) * 1000, 2),
        }
        record_chat_event(
            conversation_id=conversation_id,
            accepted=True,
            confidence=confidence,
            timings_ms=timings,
        )
        log_event(
            logging.INFO,
            "rag_generation",
            trace_id=trace_id,
            conversation_id=conversation_id,
            duration_ms=timings["generation"],
            answer_length=len(answer),
        )
        return {
            "respuesta_asistente": answer,
            "rechazada": False,
            "motivo_rechazo": None,
            "confianza_similitud": confidence,
            "umbral_confianza": round(self.confidence_threshold * 100, 2),
            "fragmentos_recuperados": len(retrieved),
            "paginas_fuente": sorted({chunk.page for chunk in retrieved}),
            "tiempos_ms": timings,
            "trace_id": trace_id,
        }