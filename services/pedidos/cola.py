
import json
import os
import time
import boto3
import pika

from abc import ABC, abstractmethod


COLA_PEDIDOS = "taqueria.pedidos"
COLA_DLQ = "taqueria.pedidos.dlq"
MAX_INTENTOS = 3


class ColaMensajes(ABC):

    @abstractmethod
    def publicar(self, mensaje):
        pass

    @abstractmethod
    def consumir(self, callback):
        pass

    def cerrar(self):
        """Libera recursos de conexión del adaptador."""
        pass


class ColaRabbitMQ(ColaMensajes):

    def __init__(self):
        self.url = os.getenv("RABBITMQ_URL", "").strip()
        if not self.url:
            raise ValueError(
                "No se encontró la variable RABBITMQ_URL. "
                "Configura usuario y contraseña explícitos en .env (sin usar guest/guest)."
            )

        self.conexion = pika.BlockingConnection(
            pika.URLParameters(self.url)
        )

        self.canal = self.conexion.channel()

        # Cola de mensajes fallidos
        self.canal.queue_declare(
            queue=COLA_DLQ,
            durable=True
        )

        # Cola principal
        self.canal.queue_declare(
            queue=COLA_PEDIDOS,
            durable=True
        )

    def publicar(self, mensaje):
        self.canal.basic_publish(
            exchange="",
            routing_key=COLA_PEDIDOS,
            body=json.dumps(mensaje),
            properties=pika.BasicProperties(
                delivery_mode=2
            )
        )

    def _publicar_en_dlq(self, mensaje, error):
        mensaje["error"] = str(error)

        self.canal.basic_publish(
            exchange="",
            routing_key=COLA_DLQ,
            body=json.dumps(mensaje),
            properties=pika.BasicProperties(
                delivery_mode=2
            )
        )

    def consumir(self, callback):

        def procesar(ch, method, properties, body):

            mensaje = None

            try:
                mensaje = json.loads(body.decode("utf-8"))

                callback(mensaje)

                # Confirmar que el mensaje se procesó correctamente
                ch.basic_ack(
                    delivery_tag=method.delivery_tag
                )

                print("Mensaje procesado correctamente.")

            except Exception as error:

                print(f"Error al procesar mensaje: {error}")

                try:
                    if mensaje is None:
                        mensaje = {
                            "mensaje_original": body.decode(
                                "utf-8",
                                errors="replace"
                            )
                        }

                    intento = 0

                    if properties.headers:
                        intento = properties.headers.get(
                            "x-attempt",
                            0
                        )

                    if intento < MAX_INTENTOS:

                        nuevo_intento = intento + 1

                        # Publicar nuevamente en la cola principal
                        ch.basic_publish(
                            exchange="",
                            routing_key=COLA_PEDIDOS,
                            body=json.dumps(mensaje),
                            properties=pika.BasicProperties(
                                delivery_mode=2,
                                headers={
                                    "x-attempt": nuevo_intento
                                }
                            )
                        )

                        print(
                            f"Reintentando mensaje. "
                            f"Intento {nuevo_intento} de {MAX_INTENTOS}"
                        )

                    else:

                        # Después de los intentos, enviar a DLQ
                        self._publicar_en_dlq(
                            mensaje,
                            error
                        )

                        print(
                            "Mensaje enviado a la cola de errores."
                        )

                    # Confirmar el mensaje original para evitar duplicados
                    ch.basic_ack(
                        delivery_tag=method.delivery_tag
                    )

                except Exception as error_reintento:
                    print(
                        f"No se pudo gestionar el reintento: "
                        f"{error_reintento}"
                    )

                    # El mensaje original se reencola si falla la conexión
                    ch.basic_nack(
                        delivery_tag=method.delivery_tag,
                        requeue=True
                    )

        self.canal.basic_qos(prefetch_count=1)

        self.canal.basic_consume(
            queue=COLA_PEDIDOS,
            on_message_callback=procesar
        )

        print("Worker esperando mensajes de RabbitMQ...")

        self.canal.start_consuming()

    def cerrar(self):
        """Cierra la conexión AMQP de forma segura."""
        if getattr(self, "conexion", None) and self.conexion.is_open:
            self.conexion.close()


class ColaSQS(ColaMensajes):

    def __init__(self):
        self.sqs = boto3.client(
            "sqs",
            region_name=os.getenv(
                "AWS_DEFAULT_REGION",
                "us-east-1"
            )
        )

        self.queue_url = os.getenv("SQS_QUEUE_URL")

        if not self.queue_url:
            raise ValueError(
                "No se encontró la variable SQS_QUEUE_URL."
            )

    def publicar(self, mensaje):
        self.sqs.send_message(
            QueueUrl=self.queue_url,
            MessageBody=json.dumps(mensaje)
        )

    def consumir(self, callback):

        print("Worker esperando mensajes de Amazon SQS...")

        while True:

            respuesta = self.sqs.receive_message(
                QueueUrl=self.queue_url,
                MaxNumberOfMessages=1,
                WaitTimeSeconds=20
            )

            mensajes = respuesta.get("Messages", [])

            for mensaje in mensajes:

                try:
                    contenido = json.loads(
                        mensaje["Body"]
                    )

                    callback(contenido)

                    self.sqs.delete_message(
                        QueueUrl=self.queue_url,
                        ReceiptHandle=mensaje["ReceiptHandle"]
                    )

                    print("Mensaje SQS procesado correctamente.")

                except Exception as error:
                    print(
                        f"Error al procesar mensaje SQS: {error}"
                    )


def get_cola():

    backend = os.getenv(
        "QUEUE_BACKEND",
        "rabbitmq"
    ).lower()

    if backend == "sqs":
        return ColaSQS()

    return ColaRabbitMQ()
