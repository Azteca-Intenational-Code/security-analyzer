<?php
/**
 * Plugin Name: SAAF Elementor
 * Description: Permite a SAAF leer y guardar documentos de Elementor con autenticación de WordPress.
 * Version: 1.0.0
 */

defined( 'ABSPATH' ) || exit;

add_action( 'rest_api_init', function () {
    register_rest_route( 'saaf/v1', '/elementor/(?P<id>[1-9][0-9]{0,9})', [
        'methods' => [ 'GET', 'POST' ],
        'permission_callback' => 'saaf_elementor_permission',
        'callback' => 'saaf_elementor_document',
    ] );
} );

function saaf_elementor_permission( WP_REST_Request $request ) {
    $id = (int) $request['id'];
    if ( ! current_user_can( 'manage_options' ) || ! current_user_can( 'edit_post', $id )
        || ! current_user_can( 'unfiltered_html' ) ) {
        return new WP_Error( 'saaf_forbidden', 'El conector requiere una cuenta administradora con permiso de edición.', [
            'status' => rest_authorization_required_code(),
        ] );
    }
    return true;
}

function saaf_elementor_document( WP_REST_Request $request ) {
    $id = (int) $request['id'];
    $post = get_post( $id );
    if ( ! did_action( 'elementor/loaded' ) || ! $post || 'publish' !== $post->post_status
        || in_array( $post->post_type, [ 'attachment', 'revision' ], true )
        || ( 'elementor_library' === $post->post_type && 'kit' === get_post_meta( $id, '_elementor_template_type', true ) ) ) {
        return new WP_Error( 'saaf_not_supported', 'No se encontró un documento publicado de Elementor compatible.', [ 'status' => 404 ] );
    }
    $values = get_post_meta( $id, '_elementor_data', false );
    $current = $values[0] ?? null;
    if ( count( $values ) !== 1 || ! is_string( $current ) || strlen( $current ) > 2000000 || ! saaf_elementor_valid_data( $current ) ) {
        return new WP_Error( 'saaf_invalid_document', 'El documento tiene datos de Elementor ausentes, duplicados o no válidos.', [
            'status' => 422,
        ] );
    }
    if ( 'GET' === $request->get_method() ) {
        return new WP_REST_Response( [ 'id' => $id, 'type' => $post->post_type, 'content' => $current ],
            200, [ 'Cache-Control' => 'private, no-store' ] );
    }

    $payload = $request->get_json_params();
    $expected = $payload['expected_sha256'] ?? null;
    $content = $payload['content'] ?? null;
    if ( ! is_string( $content ) || strlen( $content ) > 2000000 || ! saaf_elementor_valid_data( $content )
        || ! is_string( $expected ) || ! preg_match( '/\A[a-f0-9]{64}\z/', $expected ) ) {
        return new WP_Error( 'saaf_invalid_change', 'El cambio requiere datos de Elementor y una huella SHA-256.', [ 'status' => 400 ] );
    }
    if ( ! hash_equals( hash( 'sha256', $current ), $expected ) ) {
        return new WP_Error( 'saaf_document_changed', 'El documento cambió. Vuelve a leerlo antes de editar.', [ 'status' => 409 ] );
    }
    if ( $current !== $content ) {
        global $wpdb;
        // La comparación byte a byte evita perder una edición que solo cambió mayúsculas o acentos.
        $updated = $wpdb->query( $wpdb->prepare(
            "UPDATE {$wpdb->postmeta} SET meta_value = %s
             WHERE post_id = %d AND meta_key = '_elementor_data' AND HEX(meta_value) = HEX(%s)",
            $content, $id, $current
        ) );
        if ( 0 === $updated ) {
            return new WP_Error( 'saaf_document_changed', 'El documento cambió. Vuelve a leerlo antes de editar.', [ 'status' => 409 ] );
        }
        if ( 1 !== $updated ) {
            return new WP_Error( 'saaf_write_error', 'WordPress no pudo confirmar la edición.', [ 'status' => 500 ] );
        }
        wp_cache_delete( $id, 'post_meta' );
    }
    delete_post_meta( $id, '_elementor_element_cache' );
    clean_post_cache( $id );
    return new WP_REST_Response( [ 'id' => $id ], 200, [ 'Cache-Control' => 'private, no-store' ] );
}

function saaf_elementor_valid_data( $content ) {
    return is_array( json_decode( $content, false, 128 ) ) && JSON_ERROR_NONE === json_last_error();
}
